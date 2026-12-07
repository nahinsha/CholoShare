from datetime import timedelta, timezone as datetime_timezone
import re

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied

from api.exceptions import ContractError

from notifications.models import Notification
from rides.models import ACTIVE_RIDE_STATUSES, NON_TERMINAL_POOL_STATUSES, Pool, PoolMembership, RideRequest, RideStatusHistory
from vehicles.models import Vehicle

from .models import DriverProfile, GenderChangeHistory, OtpChallenge, UserAccount


PRE_START_RIDE_STATUSES = {
    RideRequest.Status.REQUESTED,
    RideRequest.Status.MATCHED,
    RideRequest.Status.ACCEPTED,
    RideRequest.Status.DRIVER_ARRIVED,
}
DRIVER_DELETION_UNASSIGN_STATUSES = {
    Pool.Status.OPEN,
    Pool.Status.ACCEPTED,
    Pool.Status.DRIVER_ARRIVED,
}
PHONE_PATTERN = re.compile(r'^\+8801[0-9]{9}$')


def _locked(queryset):
    return queryset.select_for_update(no_key=True, of=('self',))


def _driver_vehicle_id(user_id):
    return Vehicle.objects.filter(driver_id=user_id).values_list('pk', flat=True).first()


def _lock_driver_vehicle(user_id):
    vehicle_id = _driver_vehicle_id(user_id)
    if vehicle_id is None:
        return None
    return _locked(Vehicle.objects.filter(pk=vehicle_id)).first()


def _active_driver_pools(user_id):
    return Pool.objects.filter(driver_id=user_id, status__in=NON_TERMINAL_POOL_STATUSES)


def _lock_pools(pools):
    return list(_locked(pools.order_by('pk')))


def _lock_pool_rides(pool_ids):
    return list(_locked(
        RideRequest.objects.filter(
            pk__in=PoolMembership.objects.filter(
                pool_id__in=pool_ids,
                closed_at__isnull=True,
            ).values_list('ride_request_id', flat=True)
        ).order_by('pk')
    ))


def _unassign_pool(pool, rides_by_id, *, driver, reason, now):
    memberships = list(_locked(
        PoolMembership.objects.filter(pool_id=pool.pk, closed_at__isnull=True).order_by('ride_request_id')
    ))
    pool.status = Pool.Status.UNASSIGNED
    pool.closed_at = now
    pool.closed_by_type = Pool.CloserType.DRIVER
    pool.closed_by_user_id = driver.pk
    pool.closed_reason = reason
    pool.seats_taken = 0
    pool.updated_at = now
    pool.save(update_fields=[
        'status', 'closed_at', 'closed_by_type', 'closed_by_user_id',
        'closed_reason', 'seats_taken', 'updated_at',
    ])
    for membership in memberships:
        membership.closed_at = now
        membership.close_reason = PoolMembership.CloseReason.UNASSIGNED
        membership.save(update_fields=['closed_at', 'close_reason'])
        ride = rides_by_id[membership.ride_request_id]
        previous_status = ride.status
        ride.status = RideRequest.Status.REQUESTED
        ride.queued_at = now
        ride.updated_at = now
        ride.save(update_fields=['status', 'queued_at', 'updated_at'])
        RideStatusHistory.objects.create(
            ride_request_id=ride.pk,
            pool_id=pool.pk,
            from_status=previous_status,
            to_status=RideRequest.Status.REQUESTED,
            actor_type=RideStatusHistory.ActorType.DRIVER,
            changed_by_id=driver.pk,
            reason=reason,
        )
        Notification.objects.create(
            recipient_id=ride.passenger_id,
            type=Notification.Type.PASSENGER_DRIVER_UNAVAILABLE,
            ride_request_id=ride.pk,
        )


def _cancel_passenger_ride(ride, *, passenger, now):
    membership = _locked(
        PoolMembership.objects.filter(ride_request_id=ride.pk, closed_at__isnull=True)
    ).first()
    if membership:
        membership.closed_at = now
        membership.close_reason = PoolMembership.CloseReason.CANCELLED
        membership.save(update_fields=['closed_at', 'close_reason'])
    previous_status = ride.status
    ride.status = RideRequest.Status.CANCELLED
    ride.ended_at = now
    ride.updated_at = now
    ride.save(update_fields=['status', 'ended_at', 'updated_at'])
    RideStatusHistory.objects.create(
        ride_request_id=ride.pk,
        pool_id=membership.pool_id if membership else None,
        from_status=previous_status,
        to_status=RideRequest.Status.CANCELLED,
        actor_type=RideStatusHistory.ActorType.PASSENGER,
        changed_by_id=passenger.pk,
        reason='account deletion requested',
    )
    return membership


def _finish_passenger_pool_cancellations(pool_ids, memberships_by_ride, *, passenger, now):
    for pool_id in sorted(pool_ids):
        pool = _locked(Pool.objects.filter(pk=pool_id)).first()
        if pool is None:
            continue
        cancelled_memberships = [
            membership for membership in memberships_by_ride.values()
            if membership.pool_id == pool.pk
        ]
        active_memberships = list(PoolMembership.objects.filter(pool_id=pool.pk, closed_at__isnull=True))
        released_seats = sum(membership.seats for membership in cancelled_memberships)
        pool.seats_taken -= released_seats
        if not active_memberships:
            pool.status = Pool.Status.CANCELLED
            pool.closed_at = now
            pool.closed_by_type = Pool.CloserType.PASSENGER
            pool.closed_by_user_id = passenger.pk
            pool.seats_taken = 0
            pool.updated_at = now
            pool.save(update_fields=[
                'status', 'closed_at', 'closed_by_type', 'closed_by_user_id',
                'seats_taken', 'updated_at',
            ])
            continue
        if pool.status == Pool.Status.OPEN:
            active_count = len(active_memberships)
            for membership in active_memberships:
                subtotal = membership.subtotal_poisha
                discount = subtotal * 20 // 100 if active_count >= 2 else 0
                membership.discount_poisha = discount
                membership.final_poisha = subtotal - discount
                membership.save(update_fields=['discount_poisha', 'final_poisha'])
        pool.updated_at = now
        pool.save(update_fields=['seats_taken', 'updated_at'])


def _grace_started_at(user, *, now):
    if user.role == UserAccount.Role.PASSENGER:
        has_resolving_ride = RideRequest.objects.filter(
            passenger_id=user.pk,
            status__in=[RideRequest.Status.STARTED, RideRequest.Status.INTERRUPTED],
        ).exists()
    else:
        has_resolving_ride = _active_driver_pools(user.pk).exists()
    return None if has_resolving_ride else now


def request_account_deletion(user_id):
    """Apply ACC-01 under the Stage 1 global row-lock order."""
    with transaction.atomic():
        user_ref = UserAccount.objects.only('pk', 'role').get(pk=user_id)
        if user_ref.role == UserAccount.Role.DRIVER:
            _lock_driver_vehicle(user_id)
        if user_ref.role == UserAccount.Role.DRIVER:
            # Re-read the immutable one-to-one vehicle link after the vehicle lock.
            user = _locked(UserAccount.objects.filter(pk=user_id)).first()
        else:
            user = _locked(UserAccount.objects.filter(pk=user_id)).first()
        if user is None:
            return None
        if user.status == UserAccount.Status.DELETION_PENDING:
            return user
        if (
            user.status != UserAccount.Status.ACTIVE
            or user.suspended_at is not None
            or user.role not in {UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER}
        ):
            return False

        now = timezone.now()
        if user.role == UserAccount.Role.PASSENGER:
            ride_ids = list(RideRequest.objects.filter(
                passenger_id=user.pk,
                status__in=PRE_START_RIDE_STATUSES,
            ).order_by('pk').values_list('pk', flat=True))
            pool_ids = list(PoolMembership.objects.filter(
                ride_request_id__in=ride_ids,
                closed_at__isnull=True,
            ).order_by('pool_id').values_list('pool_id', flat=True).distinct())
            pools = _lock_pools(Pool.objects.filter(pk__in=pool_ids))
            locked_rides = list(_locked(
                RideRequest.objects.filter(passenger_id=user.pk).order_by('pk')
            ))
            cancelled_memberships_by_ride = {}
            for ride in locked_rides:
                if ride.status in PRE_START_RIDE_STATUSES:
                    membership = _cancel_passenger_ride(ride, passenger=user, now=now)
                    if membership:
                        cancelled_memberships_by_ride[ride.pk] = membership
            _finish_passenger_pool_cancellations(
                {membership.pool_id for membership in cancelled_memberships_by_ride.values()},
                cancelled_memberships_by_ride,
                passenger=user,
                now=now,
            )
        else:
            # Driver deletion takes Vehicle -> User -> Pools -> Rides.
            pools = _lock_pools(_active_driver_pools(user.pk))
            pool_ids = [pool.pk for pool in pools]
            locked_rides = _lock_pool_rides(pool_ids)
            rides_by_id = {ride.pk: ride for ride in locked_rides}
            for pool in pools:
                if pool.status in DRIVER_DELETION_UNASSIGN_STATUSES:
                    _unassign_pool(
                        pool,
                        rides_by_id,
                        driver=user,
                        reason='driver account deletion requested',
                        now=now,
                    )
            profile = DriverProfile.objects.filter(user_id=user.pk).first()
            if profile and profile.is_online:
                profile.is_online = False
                profile.online_changed_at = now
                profile.online_snapshot_lat = None
                profile.online_snapshot_lng = None
                profile.online_snapshot_at = None
                profile.save(update_fields=[
                    'is_online', 'online_changed_at', 'online_snapshot_lat',
                    'online_snapshot_lng', 'online_snapshot_at',
                ])

        user.status = UserAccount.Status.DELETION_PENDING
        user.deletion_requested_at = now
        user.grace_started_at = _grace_started_at(user, now=now)
        user.token_version += 1
        user.updated_at = now
        user.save(update_fields=[
            'status', 'deletion_requested_at', 'grace_started_at',
            'token_version', 'updated_at',
        ])
        from rides.matching import schedule_matching
        schedule_matching()
        return user


def set_driver_availability(user_id, *, online, reason=None, location=None):
    """Apply DRV-01/02 under Vehicle -> User -> Pool -> Ride locking."""
    with transaction.atomic():
        vehicle = _lock_driver_vehicle(user_id)
        user = _locked(UserAccount.objects.filter(pk=user_id)).first()
        if user is None:
            raise NotFound()
        if (
            user.role != UserAccount.Role.DRIVER
            or user.status != UserAccount.Status.ACTIVE
            or user.suspended_at is not None
            or user.phone_verified_at is None
        ):
            raise PermissionDenied('This action is not permitted.')

        now = timezone.now()
        if online:
            if (
                not isinstance(location, (list, tuple)) or len(location) != 2
                or any(value is None for value in location)
            ):
                raise ContractError(
                    'A current location is required to go online.',
                    code='VALIDATION_ERROR', status_code=400,
                )
            if vehicle is None or vehicle.status != Vehicle.Status.ACTIVE:
                raise ContractError(
                    'An active, non-suspended vehicle is required to go online.',
                    code='CONFLICT',
                    status_code=409,
                )
            profile, _ = DriverProfile.objects.get_or_create(user_id=user.pk)
            if not profile.is_online:
                profile.is_online = True
                profile.online_changed_at = now
                profile.online_snapshot_lat = location[0]
                profile.online_snapshot_lng = location[1]
                profile.online_snapshot_at = now
                profile.save(update_fields=[
                    'is_online', 'online_changed_at', 'online_snapshot_lat',
                    'online_snapshot_lng', 'online_snapshot_at',
                ])
            from rides.matching import schedule_matching
            schedule_matching()
            return profile, None

        pools = _lock_pools(_active_driver_pools(user.pk))
        if any(pool.status != Pool.Status.OPEN for pool in pools):
            raise ContractError(
                'The Driver cannot go offline while holding an assigned or active pool.',
                code='CONFLICT',
                status_code=409,
            )
        pool_ids = [pool.pk for pool in pools]
        rides_by_id = {ride.pk: ride for ride in _lock_pool_rides(pool_ids)}
        unassigned_pool_id = None
        for pool in pools:
            _unassign_pool(
                pool,
                rides_by_id,
                driver=user,
                reason=reason,
                now=now,
            )
            unassigned_pool_id = pool.pk

        profile, _ = DriverProfile.objects.get_or_create(user_id=user.pk)
        if profile.is_online:
            profile.is_online = False
            profile.online_changed_at = now
        profile.online_snapshot_lat = None
        profile.online_snapshot_lng = None
        profile.online_snapshot_at = None
        profile.save(update_fields=[
            'is_online', 'online_changed_at', 'online_snapshot_lat',
            'online_snapshot_lng', 'online_snapshot_at',
        ])
        if unassigned_pool_id is not None:
            from rides.matching import schedule_matching
            schedule_matching()
        return profile, unassigned_pool_id


def start_deletion_grace_if_resolved_locked(user, *, now):
    """Set grace within the caller's transaction after it locked this User first."""
    if (
        user.status != UserAccount.Status.DELETION_PENDING
        or user.grace_started_at is not None
    ):
        return False
    started_at = _grace_started_at(user, now=now)
    if started_at is None:
        return False
    user.grace_started_at = started_at
    user.updated_at = now
    user.save(update_fields=['grace_started_at', 'updated_at'])
    return True


def restore_deadline(grace_started_at):
    if grace_started_at is None:
        return None
    return grace_started_at + timedelta(days=15)


def _locked_consumed_challenge(user, challenge_id, purpose):
    if isinstance(challenge_id, bool) or not str(challenge_id).isdecimal() or int(challenge_id) < 1:
        return None
    query = OtpChallenge.objects.select_for_update().filter(
        pk=int(challenge_id), user_id=user.pk, purpose=purpose,
        consumed_at__isnull=False, invalidated_at__isnull=True,
    )
    if purpose != OtpChallenge.Purpose.PHONE_CHANGE:
        query = query.filter(target_phone=user.phone)
    return query.first()


def validate_phone_number(phone):
    return isinstance(phone, str) and PHONE_PATTERN.fullmatch(phone) is not None


def phone_change_eligible(user_id, *, new_phone, current_password):
    with transaction.atomic():
        user = _locked(UserAccount.objects.filter(pk=user_id)).first()
        if user is None or user.role not in {UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER}:
            return False, 'NOT_FOUND'
        if (
            user.status != UserAccount.Status.ACTIVE or user.suspended_at is not None
            or not user.check_password(current_password)
        ):
            return False, 'FORBIDDEN'
        if not validate_phone_number(new_phone):
            return False, 'INVALID_PHONE'
        if UserAccount.objects.filter(phone=new_phone).exclude(pk=user.pk).exists():
            return False, 'CONFLICT'
        if user.role == UserAccount.Role.PASSENGER:
            busy = RideRequest.objects.filter(
                passenger_id=user.pk, status__in=ACTIVE_RIDE_STATUSES,
            ).exists()
        else:
            busy = _active_driver_pools(user.pk).exists()
        return (not busy, 'CONFLICT' if busy else 'OK')


def apply_phone_change(user_id, challenge_id):
    new_phone = None
    try:
        with transaction.atomic():
            user = _locked(UserAccount.objects.filter(pk=user_id)).first()
            if user is None:
                return None, 'NOT_FOUND'
            if user.role not in {UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER}:
                return None, 'FORBIDDEN'
            now = timezone.now()
            challenge = _locked_consumed_challenge(
                user, challenge_id, OtpChallenge.Purpose.PHONE_CHANGE,
            )
            if challenge is None:
                return None, 'INVALID_CHALLENGE'
            if user.status != UserAccount.Status.ACTIVE or user.suspended_at is not None:
                return None, 'FORBIDDEN'
            if user.role == UserAccount.Role.PASSENGER:
                busy = RideRequest.objects.filter(
                    passenger_id=user.pk, status__in=ACTIVE_RIDE_STATUSES,
                ).exists()
            else:
                busy = _active_driver_pools(user.pk).exists()
            if busy:
                return None, 'CONFLICT'
            new_phone = challenge.target_phone
            if not validate_phone_number(new_phone):
                return None, 'INVALID_PHONE'
            if UserAccount.objects.filter(phone=new_phone).exclude(pk=user.pk).exists():
                return None, 'CONFLICT'
            if user.phone == new_phone:
                return user, 'REPLAY'
            user.phone = new_phone
            user.phone_verified_at = now
            user.token_version += 1
            user.updated_at = now
            user.save(update_fields=['phone', 'phone_verified_at', 'token_version', 'updated_at'])
            Notification.objects.create(
                recipient_id=user.pk, type=Notification.Type.PHONE_CHANGED,
            )
            return user, 'OK'
    except IntegrityError:
        # Another account may claim the target after the preflight query. The
        # transaction rollback keeps the phone, token version, and notification
        # unchanged; retain the already-consumed OTP proof as single-use.
        if new_phone and UserAccount.objects.filter(phone=new_phone).exclude(pk=user_id).exists():
            return None, 'CONFLICT'
        raise


def apply_gender_change(user_id, *, challenge_id, new_gender, current_password):
    with transaction.atomic():
        user = _locked(UserAccount.objects.filter(pk=user_id)).first()
        if user is None:
            return None, 'NOT_FOUND'
        if user.role != UserAccount.Role.PASSENGER:
            return None, 'FORBIDDEN'
        now = timezone.now()
        challenge = _locked_consumed_challenge(
            user, challenge_id, OtpChallenge.Purpose.GENDER_CHANGE,
        )
        if challenge is None:
            return None, 'INVALID_CHALLENGE'
        if (
            user.status != UserAccount.Status.ACTIVE or user.suspended_at is not None
            or not user.check_password(current_password)
        ):
            return None, 'FORBIDDEN'
        if new_gender not in UserAccount.Gender.values:
            return None, 'INVALID_GENDER'
        if RideRequest.objects.filter(
            passenger_id=user.pk, status__in=ACTIVE_RIDE_STATUSES,
        ).exists():
            return None, 'CONFLICT'
        latest = GenderChangeHistory.objects.filter(user_id=user.pk).order_by('-changed_at', '-pk').first()
        if latest is not None and latest.changed_at + timedelta(days=30) > now:
            return None, 'COOLDOWN'
        if user.gender == new_gender:
            return None, 'NO_CHANGE'
        old_gender = user.gender
        user.gender = new_gender
        user.updated_at = now
        user.save(update_fields=['gender', 'updated_at'])
        GenderChangeHistory.objects.create(
            user_id=user.pk, old_gender=old_gender, new_gender=new_gender,
            changed_at=now,
        )
        return user, 'OK'


def restore_account(user_id, *, password, confirmed, challenge_id):
    with transaction.atomic():
        user = _locked(UserAccount.objects.filter(pk=user_id)).first()
        if user is None:
            return None, 'NOT_FOUND'
        if user.role not in {UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER}:
            return None, 'FORBIDDEN'
        if user.status != UserAccount.Status.DELETION_PENDING:
            return None, 'CONFLICT'
        now = timezone.now()
        challenge = _locked_consumed_challenge(
            user, challenge_id, OtpChallenge.Purpose.ACCOUNT_RESTORE,
        )
        if challenge is None:
            return None, 'INVALID_CHALLENGE'
        if not isinstance(confirmed, bool) or not confirmed:
            return None, 'INVALID_CONFIRMATION'
        if not isinstance(password, str) or not user.check_password(password):
            return None, 'FORBIDDEN'
        deadline = restore_deadline(user.grace_started_at)
        if deadline is not None and now > deadline:
            return None, 'RESTORE_EXPIRED'
        user.status = UserAccount.Status.ACTIVE
        user.deletion_requested_at = None
        user.grace_started_at = None
        user.updated_at = now
        user.save(update_fields=[
            'status', 'deletion_requested_at', 'grace_started_at', 'updated_at',
        ])
        return user, 'OK'


def utc_timestamp(value):
    if value is None:
        return None
    return value.astimezone(datetime_timezone.utc).isoformat().replace('+00:00', 'Z')
