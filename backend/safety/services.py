from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from accounts.models import UserAccount
from accounts.services import start_deletion_grace_if_resolved_locked
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from vehicles.models import Vehicle


INTERRUPTED_RIDE_TIMEOUT = timedelta(hours=2)
INTERRUPTED_RIDE_TIMEOUT_REASON = 'interrupted ride timeout'


def auto_cancel_expired_interrupted_rides(*, now=None):
    """System-cancel each interrupted ride after its two-hour resolution window."""
    now = now or timezone.now()
    cutoff = now - INTERRUPTED_RIDE_TIMEOUT
    ride_ids = RideRequest.objects.filter(
        status=RideRequest.Status.INTERRUPTED,
        interrupted_at__lte=cutoff,
    ).order_by('pk').values_list('pk', flat=True)
    cancelled = []
    for ride_id in ride_ids.iterator():
        membership_ref = PoolMembership.objects.filter(
            ride_request_id=ride_id, closed_at__isnull=True,
        ).values('pool_id').first()
        if membership_ref is None:
            continue
        pool_ref = Pool.objects.filter(pk=membership_ref['pool_id']).values(
            'vehicle_id', 'driver_id',
        ).first()
        if pool_ref is None:
            continue
        ride_ref = RideRequest.objects.filter(pk=ride_id).values('passenger_id').first()
        if ride_ref is None:
            continue

        with transaction.atomic():
            vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(
                pk=pool_ref['vehicle_id'],
            ).first()
            user_ids = sorted({pool_ref['driver_id'], ride_ref['passenger_id']})
            users = {
                user.pk: user for user in UserAccount.objects.filter(pk__in=user_ids)
                .order_by('pk').select_for_update(no_key=True, of=('self',))
            }
            if vehicle is None or set(users) != set(user_ids):
                continue
            pool = Pool.objects.select_for_update(no_key=True, of=('self',)).filter(
                pk=membership_ref['pool_id'],
                vehicle_id=vehicle.pk,
                driver_id=pool_ref['driver_id'],
            ).first()
            if pool is None:
                continue
            active_ids = list(PoolMembership.objects.filter(
                pool_id=pool.pk, closed_at__isnull=True,
            ).order_by('ride_request_id').values_list('ride_request_id', flat=True))
            rides = list(RideRequest.objects.filter(
                pk__in=active_ids,
            ).order_by('pk').select_for_update(no_key=True, of=('self',)))
            active_memberships = list(PoolMembership.objects.filter(
                pool_id=pool.pk, closed_at__isnull=True,
            ).order_by('ride_request_id').select_for_update())
            ride = next((item for item in rides if item.pk == ride_id), None)
            membership = next((item for item in active_memberships if item.ride_request_id == ride_id), None)
            if (
                ride is None or membership is None
                or ride.status != RideRequest.Status.INTERRUPTED
                or ride.interrupted_at is None or ride.interrupted_at > cutoff
                or pool.status not in {Pool.Status.STARTED, Pool.Status.INTERRUPTED}
            ):
                continue

            previous = ride.status
            ride.status = RideRequest.Status.CANCELLED
            ride.interrupted_at = None
            ride.ended_at = now
            ride.updated_at = now
            ride.save(update_fields=['status', 'interrupted_at', 'ended_at', 'updated_at'])
            RideStatusHistory.objects.create(
                ride_request_id=ride.pk,
                pool_id=pool.pk,
                from_status=previous,
                to_status=ride.status,
                actor_type=RideStatusHistory.ActorType.SYSTEM,
                changed_by_id=None,
                reason=INTERRUPTED_RIDE_TIMEOUT_REASON,
            )
            membership.closed_at = now
            membership.close_reason = PoolMembership.CloseReason.CANCELLED
            membership.save(update_fields=['closed_at', 'close_reason'])
            pool.seats_taken = max(0, pool.seats_taken - membership.seats)
            pool.updated_at = now
            pool.save(update_fields=['seats_taken', 'updated_at'])

            all_pool_rides = list(RideRequest.objects.filter(
                poolmembership__pool_id=pool.pk,
            ).order_by('pk'))
            from rides.api import _project_pool_status
            _project_pool_status(
                pool, all_pool_rides,
                closed_by_type=Pool.CloserType.SYSTEM,
                closed_by_user_id=None,
                closed_reason=INTERRUPTED_RIDE_TIMEOUT_REASON,
            )
            start_deletion_grace_if_resolved_locked(users[ride.passenger_id], now=now)
            start_deletion_grace_if_resolved_locked(users[pool.driver_id], now=now)
            cancelled.append(ride.pk)
    return cancelled
