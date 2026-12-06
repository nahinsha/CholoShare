from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from accounts.models import DriverProfile, UserAccount
from notifications.models import Notification
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from vehicles.models import Vehicle


ACCEPTANCE_WINDOW = timedelta(minutes=5)
ACCEPTANCE_TIMEOUT_REASON = 'acceptance timeout'
DEFAULT_PASSENGER_CANCELLATION_REASON = 'Passenger cancelled without a stated reason'


def _locked(queryset):
    return queryset.select_for_update(no_key=True, of=('self',))


def _lock_pool_work(pool_id, driver_id):
    ref = Pool.objects.filter(pk=pool_id).values('vehicle_id', 'driver_id').first()
    if ref is None or ref['driver_id'] != driver_id:
        return None
    vehicle = _locked(Vehicle.objects.filter(pk=ref['vehicle_id'])).first()
    user = _locked(UserAccount.objects.filter(pk=driver_id)).first()
    if vehicle is None or user is None:
        return None
    pool = _locked(Pool.objects.filter(
        pk=pool_id,
        driver_id=driver_id,
        vehicle_id=vehicle.pk,
    )).first()
    if pool is None:
        return None
    rides = list(_locked(RideRequest.objects.filter(
        poolmembership__pool_id=pool.pk,
        poolmembership__closed_at__isnull=True,
    ).order_by('pk')))
    memberships = list(PoolMembership.objects.select_for_update().filter(
        pool_id=pool.pk,
        closed_at__isnull=True,
    ).order_by('ride_request_id'))
    by_ride = {ride.pk: ride for ride in rides}
    if any(member.ride_request_id not in by_ride for member in memberships):
        return None
    return vehicle, user, pool, by_ride, memberships


def cancel_passenger_ride(ride_id, passenger_id, *, reason=None):
    """Cancel an eligible own ride and release membership capacity exactly once."""
    from django.db import IntegrityError

    from api.permissions import access_mode, TRIP_RESOLUTION

    reference = RideRequest.objects.filter(pk=ride_id).values('passenger_id').first()
    if reference is None or reference['passenger_id'] != passenger_id:
        return None, 'NOT_FOUND'
    membership_ref = PoolMembership.objects.filter(
        ride_request_id=ride_id, closed_at__isnull=True,
    ).values('pool_id').first()
    pool_ref = Pool.objects.filter(pk=membership_ref['pool_id']).values('vehicle_id').first() if membership_ref else None
    try:
        with transaction.atomic():
            vehicle = None
            if pool_ref is not None:
                vehicle = _locked(Vehicle.objects.filter(pk=pool_ref['vehicle_id'])).first()
                if vehicle is None:
                    return None, 'NOT_FOUND'
            passenger = _locked(UserAccount.objects.filter(pk=passenger_id)).first()
            if passenger is None or passenger.role != UserAccount.Role.PASSENGER:
                return None, 'NOT_FOUND'
            current_membership_ref = PoolMembership.objects.filter(
                ride_request_id=ride_id, closed_at__isnull=True,
            ).values('pool_id').first()
            if (current_membership_ref or None) != (membership_ref or None):
                # A matcher or unassign operation won before the User lock. Retry
                # the command so it can acquire the newly required Vehicle lock first.
                return None, 'CONFLICT'
            pool = None
            rides = []
            if membership_ref is not None:
                pool = _locked(Pool.objects.filter(
                    pk=membership_ref['pool_id'], vehicle_id=vehicle.pk,
                )).first()
                if pool is None:
                    return None, 'NOT_FOUND'
                rides = list(_locked(RideRequest.objects.filter(
                    pk__in=PoolMembership.objects.filter(
                        pool_id=pool.pk,
                    ).values('ride_request_id'),
                ).order_by('pk')))
                ride = next((item for item in rides if item.pk == ride_id), None)
            else:
                ride = _locked(RideRequest.objects.filter(pk=ride_id)).first()
            if ride is None or ride.passenger_id != passenger.pk:
                return None, 'NOT_FOUND'
            if ride.status == RideRequest.Status.CANCELLED:
                last = RideStatusHistory.objects.filter(
                    ride_request_id=ride.pk,
                    to_status=RideRequest.Status.CANCELLED,
                ).order_by('-created_at', '-pk').first()
                return (ride, 'REPLAY') if last and last.actor_type == RideStatusHistory.ActorType.PASSENGER and last.changed_by_id == passenger.pk else (None, 'CONFLICT')
            cancellable = {
                RideRequest.Status.REQUESTED,
                RideRequest.Status.MATCHED,
                RideRequest.Status.ACCEPTED,
                RideRequest.Status.DRIVER_ARRIVED,
                RideRequest.Status.INTERRUPTED,
            }
            if ride.status not in cancellable:
                return None, 'CONFLICT'
            if access_mode(passenger) == TRIP_RESOLUTION and ride.status != RideRequest.Status.INTERRUPTED:
                return None, 'FORBIDDEN'
            membership = None
            if pool is not None:
                membership = PoolMembership.objects.select_for_update().filter(
                    pool_id=pool.pk, ride_request_id=ride.pk, closed_at__isnull=True,
                ).first()
                if membership is None:
                    return None, 'CONFLICT'
            now = timezone.now()
            previous = ride.status
            ride.status = RideRequest.Status.CANCELLED
            ride.interrupted_at = None
            ride.ended_at = now
            ride.updated_at = now
            ride.save(update_fields=['status', 'interrupted_at', 'ended_at', 'updated_at'])
            history_reason = reason.strip() if isinstance(reason, str) and reason.strip() else DEFAULT_PASSENGER_CANCELLATION_REASON
            RideStatusHistory.objects.create(
                ride_request_id=ride.pk,
                pool_id=pool.pk if pool is not None else None,
                from_status=previous,
                to_status=ride.status,
                actor_type=RideStatusHistory.ActorType.PASSENGER,
                changed_by_id=passenger.pk,
                reason=history_reason,
            )
            if membership is not None:
                membership.closed_at = now
                membership.close_reason = PoolMembership.CloseReason.CANCELLED
                membership.save(update_fields=['closed_at', 'close_reason'])
                pool.seats_taken -= membership.seats
                active = list(PoolMembership.objects.select_for_update().filter(
                    pool_id=pool.pk, closed_at__isnull=True,
                ).order_by('ride_request_id'))
                if not active:
                    pool.status = Pool.Status.CANCELLED
                    pool.closed_at = now
                    pool.closed_by_type = Pool.CloserType.PASSENGER
                    pool.closed_by_user_id = passenger.pk
                    pool.seats_taken = 0
                    pool.updated_at = now
                    pool.save(update_fields=[
                        'status', 'closed_at', 'closed_by_type', 'closed_by_user',
                        'seats_taken', 'updated_at',
                    ])
                else:
                    if pool.status == Pool.Status.OPEN:
                        from .matching import fare_poisha
                        active_count = len(active)
                        for row in active:
                            active_ride = next(item for item in rides if item.pk == row.ride_request_id)
                            subtotal, discount, final = fare_poisha(active_ride.distance_m, active_count)
                            row.subtotal_poisha = subtotal
                            row.discount_poisha = discount
                            row.final_poisha = final
                            row.save(update_fields=['subtotal_poisha', 'discount_poisha', 'final_poisha'])
                    pool.updated_at = now
                    pool.save(update_fields=['seats_taken', 'updated_at'])
                    from .api import _project_pool_status
                    _project_pool_status(pool, rides)
            from .matching import schedule_matching
            schedule_matching()
            return ride, 'OK'
    except IntegrityError:
        return None, 'CONFLICT'


def accept_pool(pool_id, driver_id):
    with transaction.atomic():
        locked = _lock_pool_work(pool_id, driver_id)
        if locked is None:
            return None, 'NOT_FOUND'
        vehicle, driver, pool, rides_by_id, memberships = locked
        if driver.role != UserAccount.Role.DRIVER:
            return None, 'FORBIDDEN'
        if pool.status == Pool.Status.ACCEPTED:
            return pool, 'OK'
        if driver.status != UserAccount.Status.ACTIVE or driver.suspended_at is not None or driver.phone_verified_at is None:
            return None, 'FORBIDDEN'
        profile = DriverProfile.objects.filter(user_id=driver.pk).first()
        if profile is None or not profile.is_online or vehicle.status != Vehicle.Status.ACTIVE:
            return None, 'CONFLICT'
        if pool.status != Pool.Status.OPEN:
            return None, 'CONFLICT'
        now = timezone.now()
        if now >= pool.created_at + ACCEPTANCE_WINDOW:
            return None, 'CONFLICT'
        if not memberships or any(rides_by_id[m.ride_request_id].status != RideRequest.Status.MATCHED for m in memberships):
            return None, 'CONFLICT'

        pool.status = Pool.Status.ACCEPTED
        pool.updated_at = now
        pool.save(update_fields=['status', 'updated_at'])
        for membership in memberships:
            ride = rides_by_id[membership.ride_request_id]
            previous = ride.status
            ride.status = RideRequest.Status.ACCEPTED
            ride.updated_at = now
            ride.save(update_fields=['status', 'updated_at'])
            RideStatusHistory.objects.create(
                ride_request_id=ride.pk,
                pool_id=pool.pk,
                from_status=previous,
                to_status=ride.status,
                actor_type=RideStatusHistory.ActorType.DRIVER,
                changed_by_id=driver.pk,
            )
        return pool, 'OK'


def unassign_driver_pool(pool_id, driver_id, *, reason, reject=False):
    """Apply the source-defined Driver reject or manual unassign transition."""
    with transaction.atomic():
        locked = _lock_pool_work(pool_id, driver_id)
        if locked is None:
            return None, 'NOT_FOUND'
        vehicle, driver, pool, rides_by_id, memberships = locked
        if driver.role != UserAccount.Role.DRIVER:
            return None, 'FORBIDDEN'
        if (
            driver.status != UserAccount.Status.ACTIVE
            or driver.suspended_at is not None
            or driver.phone_verified_at is None
            or vehicle.status != Vehicle.Status.ACTIVE
        ):
            return None, 'FORBIDDEN'
        allowed = {Pool.Status.OPEN} if reject else {
            Pool.Status.OPEN, Pool.Status.ACCEPTED, Pool.Status.DRIVER_ARRIVED,
        }
        if pool.status == Pool.Status.UNASSIGNED and pool.closed_by_type == Pool.CloserType.DRIVER:
            return pool, 'OK'
        if pool.status not in allowed:
            return None, 'CONFLICT'
        now = timezone.now()
        # Account deletion already owns the shared driver unassignment workflow.
        # Reuse it so ride history, membership closure, seat accounting and
        # passenger notifications stay identical across both entry points.
        from accounts.services import _unassign_pool

        _unassign_pool(pool, rides_by_id, driver=driver, reason=reason, now=now)
        from .matching import schedule_matching
        schedule_matching()
        return pool, 'OK'


def expire_open_pools(*, now=None):
    """Unassign OPEN pools whose server-side five-minute acceptance window elapsed."""
    now = now or timezone.now()
    cutoff = now - ACCEPTANCE_WINDOW
    pool_refs = list(Pool.objects.filter(
        status=Pool.Status.OPEN,
        created_at__lte=cutoff,
    ).order_by('pk').values_list('pk', 'driver_id'))
    expired_ids = []
    for pool_id, driver_id in pool_refs:
        with transaction.atomic():
            locked = _lock_pool_work(pool_id, driver_id)
            if locked is None:
                continue
            _, _, pool, rides_by_id, memberships = locked
            if pool.status != Pool.Status.OPEN or pool.created_at + ACCEPTANCE_WINDOW > now:
                continue
            pool.status = Pool.Status.UNASSIGNED
            pool.closed_at = now
            pool.closed_by_type = Pool.CloserType.SYSTEM
            pool.closed_by_user_id = None
            pool.closed_reason = ACCEPTANCE_TIMEOUT_REASON
            pool.seats_taken = 0
            pool.updated_at = now
            pool.save(update_fields=[
                'status', 'closed_at', 'closed_by_type', 'closed_by_user_id',
                'closed_reason', 'seats_taken', 'updated_at',
            ])
            for membership in memberships:
                ride = rides_by_id[membership.ride_request_id]
                previous = ride.status
                membership.closed_at = now
                membership.close_reason = PoolMembership.CloseReason.UNASSIGNED
                membership.save(update_fields=['closed_at', 'close_reason'])
                ride.status = RideRequest.Status.REQUESTED
                ride.queued_at = now
                ride.updated_at = now
                ride.save(update_fields=['status', 'queued_at', 'updated_at'])
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk,
                    pool_id=pool.pk,
                    from_status=previous,
                    to_status=ride.status,
                    actor_type=RideStatusHistory.ActorType.SYSTEM,
                    changed_by_id=None,
                    reason=ACCEPTANCE_TIMEOUT_REASON,
                )
                Notification.objects.create(
                    recipient_id=ride.passenger_id,
                    type=Notification.Type.PASSENGER_DRIVER_UNAVAILABLE,
                    ride_request_id=ride.pk,
                )
            expired_ids.append(pool.pk)
            from .matching import schedule_matching
            schedule_matching()
    return expired_ids
