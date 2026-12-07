"""Transactional Admin lifecycle operations."""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import DriverProfile, UserAccount
from notifications.models import Notification
from rides.models import NON_TERMINAL_POOL_STATUSES, Pool, PoolMembership, RideRequest, RideStatusHistory
from safety.models import DriverComplaint
from vehicles.models import Vehicle

from .models import AdminAuditLog


PRE_START = {
    RideRequest.Status.REQUESTED,
    RideRequest.Status.MATCHED,
    RideRequest.Status.ACCEPTED,
    RideRequest.Status.DRIVER_ARRIVED,
}
ADMIN_UNASSIGN = {
    Pool.Status.OPEN,
    Pool.Status.ACCEPTED,
    Pool.Status.DRIVER_ARRIVED,
}


class _DecisionConflict(Exception):
    pass


def _locked(queryset):
    return queryset.select_for_update(no_key=True, of=('self',))


def _lock_vehicles(vehicle_ids):
    return list(_locked(Vehicle.objects.filter(pk__in=sorted(set(vehicle_ids))).order_by('pk')))


def _lock_pools(pool_ids):
    return list(_locked(Pool.objects.filter(pk__in=sorted(set(pool_ids))).order_by('pk')))


def _lock_rides(ride_ids):
    return list(_locked(RideRequest.objects.filter(pk__in=sorted(set(ride_ids))).order_by('pk')))


def _unassign_pool(pool, memberships, rides_by_id, *, admin, reason, now):
    pool.status = Pool.Status.UNASSIGNED
    pool.closed_at = now
    pool.closed_by_type = Pool.CloserType.ADMIN
    pool.closed_by_user_id = admin.pk
    pool.closed_reason = reason
    pool.seats_taken = 0
    pool.updated_at = now
    pool.save(update_fields=[
        'status', 'closed_at', 'closed_by_type', 'closed_by_user',
        'closed_reason', 'seats_taken', 'updated_at',
    ])
    for membership in memberships:
        if membership.pool_id != pool.pk or membership.closed_at is not None:
            continue
        ride = rides_by_id[membership.ride_request_id]
        membership.closed_at = now
        membership.close_reason = PoolMembership.CloseReason.UNASSIGNED
        membership.save(update_fields=['closed_at', 'close_reason'])
        previous = ride.status
        ride.status = RideRequest.Status.REQUESTED
        ride.queued_at = now
        ride.updated_at = now
        ride.save(update_fields=['status', 'queued_at', 'updated_at'])
        RideStatusHistory.objects.create(
            ride_request_id=ride.pk, pool_id=pool.pk, from_status=previous,
            to_status=ride.status, actor_type=RideStatusHistory.ActorType.ADMIN,
            changed_by_id=admin.pk, reason=reason,
        )
        Notification.objects.create(
            recipient_id=ride.passenger_id,
            type=Notification.Type.PASSENGER_DRIVER_UNAVAILABLE,
            ride_request_id=ride.pk,
        )


def _schedule_matching():
    from rides.matching import schedule_matching
    schedule_matching()


def suspend_user(user_id, *, admin, reason):
    """Suspend a Passenger/Driver with the source-defined role-specific effects."""
    ref = UserAccount.objects.filter(pk=user_id).values('role', 'status').first()
    if ref is None or ref['role'] not in {UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER}:
        return None, 'NOT_FOUND'

    vehicle_ids = []
    pool_ids = []
    if ref['role'] == UserAccount.Role.DRIVER:
        vehicle_ids = list(Vehicle.objects.filter(driver_id=user_id).order_by('pk').values_list('pk', flat=True))
        pool_ids = list(Pool.objects.filter(
            driver_id=user_id, status__in=NON_TERMINAL_POOL_STATUSES,
        ).order_by('pk').values_list('pk', flat=True))
    else:
        pool_ids = list(PoolMembership.objects.filter(
            ride_request__passenger_id=user_id,
            ride_request__status__in=PRE_START,
            closed_at__isnull=True,
        ).order_by('pool_id').values_list('pool_id', flat=True).distinct())
        vehicle_ids = list(Pool.objects.filter(pk__in=pool_ids).order_by('vehicle_id')
                           .values_list('vehicle_id', flat=True).distinct())

    with transaction.atomic():
        vehicles = _lock_vehicles(vehicle_ids)
        user = _locked(UserAccount.objects.filter(pk=user_id)).first()
        if user is None or user.role not in {UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER}:
            return None, 'NOT_FOUND'
        if user.status == UserAccount.Status.ANONYMIZED:
            return None, 'NOT_FOUND'
        if user.suspended_at is not None:
            latest = AdminAuditLog.objects.filter(
                action__in=[AdminAuditLog.Action.USER_SUSPEND, AdminAuditLog.Action.USER_REACTIVATE],
                target_type=AdminAuditLog.TargetType.USER, target_id=user.pk,
            ).order_by('-created_at', '-pk').first()
            if latest and latest.action == AdminAuditLog.Action.USER_SUSPEND and latest.admin_id == admin.pk:
                return user, 'REPLAY'
            return user, 'CONFLICT'

        if user.role == UserAccount.Role.DRIVER:
            pool_ids = list(Pool.objects.filter(
                driver_id=user.pk, status__in=NON_TERMINAL_POOL_STATUSES,
            ).order_by('pk').values_list('pk', flat=True))
            locked_pools = _lock_pools(pool_ids)
            ride_ids = list(PoolMembership.objects.filter(
                pool_id__in=pool_ids, closed_at__isnull=True,
            ).values_list('ride_request_id', flat=True))
            rides = _lock_rides(ride_ids)
            memberships = list(PoolMembership.objects.filter(
                pool_id__in=pool_ids, closed_at__isnull=True,
            ).order_by('pool_id', 'ride_request_id').select_for_update())
            rides_by_id = {ride.pk: ride for ride in rides}
            pool_by_id = {pool.pk: pool for pool in locked_pools}
            now = timezone.now()
            user.suspended_at = now
            user.updated_at = now
            user.save(update_fields=['suspended_at', 'updated_at'])
            profile = DriverProfile.objects.filter(user_id=user.pk).first()
            if profile and profile.is_online:
                profile.is_online = False
                profile.online_changed_at = now
                profile.save(update_fields=['is_online', 'online_changed_at'])
            affected_pools = []
            affected_ride_statuses = []
            for pool in locked_pools:
                if pool.status not in ADMIN_UNASSIGN:
                    continue
                affected_pools.append(pool.pk)
                affected_ride_statuses.extend([
                    {'ride_id': str(item.ride_request_id), 'status': rides_by_id[item.ride_request_id].status}
                    for item in memberships if item.pool_id == pool.pk
                ])
                _unassign_pool(pool, memberships, rides_by_id, admin=admin, reason=reason, now=now)
            AdminAuditLog.objects.create(
                admin=admin,
                action=AdminAuditLog.Action.USER_SUSPEND,
                target_type=AdminAuditLog.TargetType.USER,
                target_id=user.pk,
                reason=reason,
                metadata={
                    'affected_pool_ids': [str(pk) for pk in affected_pools],
                    'previous_ride_statuses': affected_ride_statuses,
                },
            )
            if affected_pools:
                _schedule_matching()
            return user, 'OK'

        # Passenger suspension follows Vehicle -> User -> Pool -> Ride. Recheck
        # the affected membership set after locks; one bounded retry is handled
        # by the caller-facing conflict instead of mutating a stale set.
        locked_pools = _lock_pools(pool_ids)
        affected_ride_refs = list(PoolMembership.objects.filter(
            pool_id__in=pool_ids,
        ).values_list('ride_request_id', 'ride_request__passenger_id'))
        own_unpooled_ids = list(RideRequest.objects.filter(
            passenger_id=user.pk, status__in=PRE_START,
        ).values_list('pk', flat=True))
        ride_ids = [ride_id for ride_id, _ in affected_ride_refs] + own_unpooled_ids
        rides = _lock_rides(ride_ids)
        memberships = list(PoolMembership.objects.filter(
            pool_id__in=pool_ids, closed_at__isnull=True,
        ).order_by('pool_id', 'ride_request_id').select_for_update())
        current_pool_ids = sorted(set(PoolMembership.objects.filter(
            ride_request__passenger_id=user.pk,
            ride_request__status__in=PRE_START,
            closed_at__isnull=True,
        ).values_list('pool_id', flat=True)))
        if current_pool_ids != sorted(set(pool_ids)):
            return None, 'RETRY'
        rides_by_id = {ride.pk: ride for ride in rides}
        member_by_ride = {item.ride_request_id: item for item in memberships}
        now = timezone.now()
        user.suspended_at = now
        user.updated_at = now
        user.save(update_fields=['suspended_at', 'updated_at'])
        affected_pool_ids = set()
        previous_statuses = []
        freed_pools = set()
        for ride in rides:
            if ride.passenger_id != user.pk or ride.status not in PRE_START:
                continue
            previous = ride.status
            membership = member_by_ride.get(ride.pk)
            pool = next((row for row in locked_pools if membership and row.pk == membership.pool_id), None)
            if membership:
                affected_pool_ids.add(membership.pool_id)
                if pool and pool.status in {Pool.Status.OPEN, Pool.Status.ACCEPTED}:
                    freed_pools.add(pool.pk)
                membership.closed_at = now
                membership.close_reason = PoolMembership.CloseReason.CANCELLED
                membership.save(update_fields=['closed_at', 'close_reason'])
            ride.status = RideRequest.Status.CANCELLED
            ride.ended_at = now
            ride.updated_at = now
            ride.save(update_fields=['status', 'ended_at', 'updated_at'])
            RideStatusHistory.objects.create(
                ride_request_id=ride.pk, pool_id=pool.pk if pool else None,
                from_status=previous, to_status=ride.status,
                actor_type=RideStatusHistory.ActorType.ADMIN, changed_by_id=admin.pk,
                reason='passenger suspended',
            )
            previous_statuses.append({'ride_id': str(ride.pk), 'status': previous})

        for pool in locked_pools:
            if pool.pk not in affected_pool_ids:
                continue
            active_memberships = [item for item in memberships if item.pool_id == pool.pk and item.closed_at is None]
            pool.seats_taken = sum(item.seats for item in active_memberships)
            from rides.api import _project_pool_status
            pool_rides = [
                rides_by_id[item['ride_request_id']]
                for item in PoolMembership.objects.filter(pool_id=pool.pk).values('ride_request_id')
                if item['ride_request_id'] in rides_by_id
            ]
            if not active_memberships:
                pool.seats_taken = 0
                pool.save(update_fields=['seats_taken'])
                _project_pool_status(
                    pool, pool_rides,
                    closed_by_type=Pool.CloserType.ADMIN,
                    closed_by_user_id=admin.pk,
                )
                continue
            if pool.status == Pool.Status.OPEN:
                from rides.matching import fare_poisha
                active_count = len(active_memberships)
                for membership in active_memberships:
                    ride = rides_by_id[membership.ride_request_id]
                    subtotal, discount, final = fare_poisha(ride.distance_m, active_count)
                    membership.subtotal_poisha = subtotal
                    membership.discount_poisha = discount
                    membership.final_poisha = final
                    membership.save(update_fields=['subtotal_poisha', 'discount_poisha', 'final_poisha'])
            pool.updated_at = now
            pool.save(update_fields=['seats_taken', 'updated_at'])
            _project_pool_status(
                pool, pool_rides,
                closed_by_type=Pool.CloserType.ADMIN,
                closed_by_user_id=admin.pk,
            )

        AdminAuditLog.objects.create(
            admin=admin,
            action=AdminAuditLog.Action.USER_SUSPEND,
            target_type=AdminAuditLog.TargetType.USER,
            target_id=user.pk,
            reason=reason,
            metadata={
                'affected_pool_ids': [str(pk) for pk in sorted(affected_pool_ids)],
                'previous_ride_statuses': previous_statuses,
            },
        )
        if freed_pools:
            _schedule_matching()
        return user, 'OK'


def suspend_vehicle(vehicle_id, *, admin, reason):
    ref = Vehicle.objects.filter(pk=vehicle_id).values('driver_id').first()
    if ref is None:
        return None, 'NOT_FOUND'
    driver_id = ref['driver_id']
    pool_ids = list(Pool.objects.filter(
        vehicle_id=vehicle_id, status__in=NON_TERMINAL_POOL_STATUSES,
    ).order_by('pk').values_list('pk', flat=True))
    with transaction.atomic():
        vehicle = _locked(Vehicle.objects.filter(pk=vehicle_id)).first()
        if vehicle is None:
            return None, 'NOT_FOUND'
        driver = _locked(UserAccount.objects.filter(pk=driver_id)).first()
        if driver is None:
            return None, 'NOT_FOUND'
        if vehicle.status == Vehicle.Status.SUSPENDED:
            latest = AdminAuditLog.objects.filter(
                action__in=[AdminAuditLog.Action.VEHICLE_SUSPEND, AdminAuditLog.Action.VEHICLE_REACTIVATE],
                target_type=AdminAuditLog.TargetType.VEHICLE, target_id=vehicle.pk,
            ).order_by('-created_at', '-pk').first()
            return (vehicle, 'REPLAY') if latest and latest.action == AdminAuditLog.Action.VEHICLE_SUSPEND and latest.admin_id == admin.pk else (vehicle, 'CONFLICT')
        pool_ids = list(Pool.objects.filter(
            vehicle_id=vehicle.pk, status__in=NON_TERMINAL_POOL_STATUSES,
        ).order_by('pk').values_list('pk', flat=True))
        locked_pools = _lock_pools(pool_ids)
        ride_ids = list(PoolMembership.objects.filter(
            pool_id__in=pool_ids, closed_at__isnull=True,
        ).values_list('ride_request_id', flat=True))
        rides = _lock_rides(ride_ids)
        memberships = list(PoolMembership.objects.filter(
            pool_id__in=pool_ids, closed_at__isnull=True,
        ).order_by('pool_id', 'ride_request_id').select_for_update())
        rides_by_id = {ride.pk: ride for ride in rides}
        now = timezone.now()
        vehicle.status = Vehicle.Status.SUSPENDED
        vehicle.status_changed_at = now
        vehicle.updated_at = now
        vehicle.save(update_fields=['status', 'status_changed_at', 'updated_at'])
        profile = DriverProfile.objects.filter(user_id=driver.pk).first()
        if profile and profile.is_online:
            profile.is_online = False
            profile.online_changed_at = now
            profile.save(update_fields=['is_online', 'online_changed_at'])
        affected = []
        previous_statuses = []
        for pool in locked_pools:
            if pool.status not in ADMIN_UNASSIGN:
                continue
            affected.append(pool.pk)
            previous_statuses.extend([
                {'ride_id': str(item.ride_request_id), 'status': rides_by_id[item.ride_request_id].status}
                for item in memberships if item.pool_id == pool.pk
            ])
            _unassign_pool(pool, memberships, rides_by_id, admin=admin, reason=reason, now=now)
        AdminAuditLog.objects.create(
            admin=admin,
            action=AdminAuditLog.Action.VEHICLE_SUSPEND,
            target_type=AdminAuditLog.TargetType.VEHICLE,
            target_id=vehicle.pk,
            reason=reason,
            metadata={'affected_pool_ids': [str(pk) for pk in affected], 'previous_ride_statuses': previous_statuses},
        )
        if affected:
            _schedule_matching()
    return vehicle, 'OK'


def force_unassign_pool(pool_id, *, admin, reason):
    ref = Pool.objects.filter(pk=pool_id).values('vehicle_id', 'driver_id').first()
    if ref is None:
        return None, 'NOT_FOUND'
    with transaction.atomic():
        vehicle = _locked(Vehicle.objects.filter(pk=ref['vehicle_id'])).first()
        if vehicle is None:
            return None, 'NOT_FOUND'
        _lock_users = list(UserAccount.objects.filter(pk=ref['driver_id']).order_by('pk').select_for_update(no_key=True, of=('self',)))
        pool = _locked(Pool.objects.filter(pk=pool_id, vehicle_id=vehicle.pk)).first()
        if pool is None:
            return None, 'NOT_FOUND'
        if pool.status == Pool.Status.UNASSIGNED and pool.closed_by_type == Pool.CloserType.ADMIN:
            latest = AdminAuditLog.objects.filter(
                action=AdminAuditLog.Action.POOL_FORCE_UNASSIGN,
                target_type=AdminAuditLog.TargetType.POOL, target_id=pool.pk,
            ).order_by('-created_at', '-pk').first()
            return (pool, 'REPLAY') if latest and latest.admin_id == admin.pk else (pool, 'CONFLICT')
        if pool.status not in ADMIN_UNASSIGN:
            return pool, 'CONFLICT'
        memberships = list(PoolMembership.objects.filter(
            pool_id=pool.pk, closed_at__isnull=True,
        ).order_by('ride_request_id'))
        rides_by_id = {ride.pk: ride for ride in _lock_rides([m.ride_request_id for m in memberships])}
        memberships = list(PoolMembership.objects.filter(
            pool_id=pool.pk, closed_at__isnull=True,
        ).order_by('ride_request_id').select_for_update())
        previous = [{'ride_id': str(m.ride_request_id), 'status': rides_by_id[m.ride_request_id].status} for m in memberships]
        _unassign_pool(pool, memberships, rides_by_id, admin=admin, reason=reason, now=timezone.now())
        AdminAuditLog.objects.create(
            admin=admin, action=AdminAuditLog.Action.POOL_FORCE_UNASSIGN,
            target_type=AdminAuditLog.TargetType.POOL, target_id=pool.pk,
            reason=reason,
            metadata={'affected_ride_ids': [item['ride_id'] for item in previous], 'previous_ride_statuses': previous},
        )
        _schedule_matching()
    return pool, 'OK'


def admin_cancel_ride(ride_id, *, admin, reason):
    """Cancel an Admin-authorized pre-start ride atomically with its audit."""
    membership_ref = PoolMembership.objects.filter(
        ride_request_id=ride_id, closed_at__isnull=True,
    ).values('pool_id').first()
    pool_id = membership_ref['pool_id'] if membership_ref else None
    with transaction.atomic():
        pool = _locked(Pool.objects.filter(pk=pool_id)).first() if pool_id is not None else None
        pool_ride_ids = list(PoolMembership.objects.filter(
            pool_id=pool.pk, closed_at__isnull=True,
        ).values_list('ride_request_id', flat=True)) if pool is not None else []
        locked_rides = _lock_rides(pool_ride_ids + [ride_id])
        ride = next((row for row in locked_rides if row.pk == ride_id), None)
        if ride is None:
            return None, 'NOT_FOUND'
        if ride.status == RideRequest.Status.CANCELLED:
            latest = AdminAuditLog.objects.filter(
                action=AdminAuditLog.Action.RIDE_CANCEL,
                target_type=AdminAuditLog.TargetType.RIDE_REQUEST,
                target_id=ride.pk,
            ).order_by('-created_at', '-pk').first()
            if latest and latest.admin_id == admin.pk:
                return ride, 'REPLAY'
            return ride, 'CONFLICT'
        allowed_admin_cancel = PRE_START | {
            RideRequest.Status.STARTED, RideRequest.Status.INTERRUPTED,
        }
        if ride.status not in allowed_admin_cancel:
            return ride, 'CONFLICT'
        membership = None
        if pool is not None:
            membership = PoolMembership.objects.select_for_update().filter(
                pool_id=pool.pk, ride_request_id=ride.pk, closed_at__isnull=True,
            ).first()
        if membership_ref and (pool is None or membership is None or membership.pool_id != membership_ref['pool_id']):
            return ride, 'RETRY'
        previous = ride.status
        now = timezone.now()
        if membership is not None:
            membership.closed_at = now
            membership.close_reason = PoolMembership.CloseReason.CANCELLED
            membership.save(update_fields=['closed_at', 'close_reason'])
            pool.seats_taken = max(0, pool.seats_taken - membership.seats)
        ride.status = RideRequest.Status.CANCELLED
        ride.ended_at = now
        ride.updated_at = now
        ride.save(update_fields=['status', 'ended_at', 'updated_at'])
        RideStatusHistory.objects.create(
            ride_request_id=ride.pk, pool_id=pool.pk if pool else None,
            from_status=previous, to_status=ride.status,
            actor_type=RideStatusHistory.ActorType.ADMIN, changed_by_id=admin.pk,
            reason=reason,
        )
        rematch = False
        if pool is not None:
            active = list(PoolMembership.objects.filter(
                pool_id=pool.pk, closed_at__isnull=True,
            ).select_related('ride_request').order_by('ride_request_id'))
            from rides.api import _project_pool_status
            all_pool_rides = list(RideRequest.objects.filter(
                poolmembership__pool_id=pool.pk,
            ).order_by('pk'))
            if not active:
                pool.seats_taken = 0
                pool.save(update_fields=['seats_taken'])
                _project_pool_status(
                    pool, all_pool_rides,
                    closed_by_type=Pool.CloserType.ADMIN,
                    closed_by_user_id=admin.pk,
                )
            else:
                pool.seats_taken = sum(row.seats for row in active)
                if pool.status in {Pool.Status.OPEN, Pool.Status.ACCEPTED} and pool.seats_taken < pool.capacity_snapshot:
                    rematch = True
                if pool.status == Pool.Status.OPEN:
                    from rides.matching import fare_poisha
                    active_count = len(active)
                    for row in active:
                        subtotal, discount, final = fare_poisha(row.ride_request.distance_m, active_count)
                        if (row.subtotal_poisha, row.discount_poisha, row.final_poisha) != (subtotal, discount, final):
                            row.subtotal_poisha = subtotal
                            row.discount_poisha = discount
                            row.final_poisha = final
                            row.save(update_fields=['subtotal_poisha', 'discount_poisha', 'final_poisha'])
                pool.updated_at = now
                pool.save(update_fields=['seats_taken', 'updated_at'])
                _project_pool_status(
                    pool, all_pool_rides,
                    closed_by_type=Pool.CloserType.ADMIN,
                    closed_by_user_id=admin.pk,
                )
        AdminAuditLog.objects.create(
            admin=admin, action=AdminAuditLog.Action.RIDE_CANCEL,
            target_type=AdminAuditLog.TargetType.RIDE_REQUEST,
            target_id=ride.pk, reason=reason,
            metadata={'previous_status': previous, 'pool_id': str(pool.pk) if pool else None},
        )
        if rematch:
            _schedule_matching()
        return ride, 'OK'


def decide_complaint(complaint_id, *, admin, decision, reason, decision_note, admin_message=None):
    """Resolve a complaint; SUSPEND nests the complete suspension transaction."""
    ref = DriverComplaint.objects.filter(pk=complaint_id).values('driver_id', 'status').first()
    if ref is None:
        return None, 'NOT_FOUND'
    try:
        with transaction.atomic():
            if decision == DriverComplaint.Decision.SUSPEND:
                _, outcome = suspend_user(ref['driver_id'], admin=admin, reason=reason)
                if outcome != 'OK':
                    return None, outcome
            complaint = DriverComplaint.objects.select_for_update().filter(pk=complaint_id).first()
            if complaint is None:
                if decision == DriverComplaint.Decision.SUSPEND:
                    raise _DecisionConflict()
                return None, 'NOT_FOUND'
            if complaint.status == DriverComplaint.Status.RESOLVED:
                latest = AdminAuditLog.objects.filter(
                    action=AdminAuditLog.Action.COMPLAINT_DECISION,
                    target_type=AdminAuditLog.TargetType.DRIVER_COMPLAINT,
                    target_id=complaint.pk,
                ).order_by('-created_at', '-pk').first()
                if latest and latest.admin_id == admin.pk:
                    if decision == DriverComplaint.Decision.SUSPEND:
                        raise _DecisionConflict()
                    return complaint, 'REPLAY'
                if decision == DriverComplaint.Decision.SUSPEND:
                    raise _DecisionConflict()
                return complaint, 'CONFLICT'
            if complaint.status not in {DriverComplaint.Status.OPEN, DriverComplaint.Status.UNDER_REVIEW}:
                if decision == DriverComplaint.Decision.SUSPEND:
                    raise _DecisionConflict()
                return complaint, 'CONFLICT'
            if decision == DriverComplaint.Decision.WARNING:
                if not admin_message or not admin_message.strip():
                    return complaint, 'INVALID_WARNING'
            elif admin_message is not None:
                return complaint, 'INVALID_MESSAGE'
            now = timezone.now()
            complaint.status = DriverComplaint.Status.RESOLVED
            complaint.decision = decision
            complaint.decided_at = now
            complaint.decided_by_id = admin.pk
            complaint.decision_note = decision_note
            complaint.admin_message = admin_message.strip() if admin_message is not None else None
            complaint.save(update_fields=[
                'status', 'decision', 'decided_at', 'decided_by',
                'decision_note', 'admin_message',
            ])
            AdminAuditLog.objects.create(
                admin=admin, action=AdminAuditLog.Action.COMPLAINT_DECISION,
                target_type=AdminAuditLog.TargetType.DRIVER_COMPLAINT,
                target_id=complaint.pk, reason=reason,
            metadata={'decision': decision},
            )
            return complaint, 'OK'
    except _DecisionConflict:
        return None, 'CONFLICT'
