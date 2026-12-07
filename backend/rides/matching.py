"""Phase 1 corridor matching and transactional booking services."""

import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import DriverProfile, UserAccount
from notifications.models import Notification
from vehicles.models import Vehicle

from .models import Pool, PoolMembership, RideRequest, RideStatusHistory
from .phase2 import haversine_metres, is_phase2, plan_pool_route, routes_compatible


logger = logging.getLogger(__name__)
MATCH_WINDOW = timedelta(minutes=5)


def fare_poisha(distance_m, active_member_count):
    """Calculate the source-defined integer-poisha fare without float arithmetic."""
    if isinstance(distance_m, bool) or not isinstance(distance_m, int) or distance_m <= 0:
        raise ValueError('distance_m must be a positive integer')
    if isinstance(active_member_count, bool) or not isinstance(active_member_count, int) or active_member_count < 1:
        raise ValueError('active_member_count must be a positive integer')
    distance_component = (distance_m * 1500 + 500) // 1000
    subtotal = 3000 + distance_component
    discount = subtotal * 20 // 100 if active_member_count >= 2 else 0
    return subtotal, discount, subtotal - discount


def _route_compatible(ride, members):
    if not members:
        return True
    if ride.pickup_zone is None or ride.destination_zone is None:
        return False
    pickup = ride.pickup_zone
    direction = 1 if ride.destination_zone > pickup else -1
    return all(
        member.ride_request.pickup_zone == pickup
        and member.ride_request.destination_zone is not None
        and (1 if member.ride_request.destination_zone > pickup else -1) == direction
        for member in members
    )


def _window_compatible(ride, members):
    queued = [ride.queued_at, *(member.ride_request.queued_at for member in members)]
    return max(queued) - min(queued) <= MATCH_WINDOW


def _vehicle_preferences_match(ride, vehicle):
    ac_matches = (
        ride.vehicle_preference != 'PRIVATE_CAR'
        or ride.ac_preference in {'ANY', vehicle.ac_type}
    )
    return (
        (ride.vehicle_preference == 'ANY' or ride.vehicle_preference == vehicle.vehicle_type)
        and ac_matches
    )


def _pool_gender_compatible(ride, pool, members):
    """Enforce female-only preference and membership inside matching transactions."""
    if ride.pool_preference == 'FEMALE_ONLY' and not pool.female_only:
        return False
    if not pool.female_only:
        return True
    if ride.passenger.gender != UserAccount.Gender.FEMALE:
        return False
    return all(
        member.ride_request.passenger.gender == UserAccount.Gender.FEMALE
        for member in members
    )


def _candidate_pool_queryset(ride):
    pools = Pool.objects.filter(
        status__in=[Pool.Status.OPEN, Pool.Status.ACCEPTED],
        poolmembership__closed_at__isnull=True,
    )
    if not is_phase2():
        pools = pools.filter(poolmembership__ride_request__pickup_zone=ride.pickup_zone)
    return pools


def find_compatible(ride):
    """Return a stable, read-only list of candidate OPEN/ACCEPTED pool IDs."""
    if ride.status != RideRequest.Status.REQUESTED:
        return []
    candidates = []
    pools = _candidate_pool_queryset(ride).order_by('created_at', 'pk').distinct()
    for pool in pools:
        vehicle = Vehicle.objects.filter(pk=pool.vehicle_id).first()
        driver = UserAccount.objects.filter(pk=pool.driver_id).first()
        profile = DriverProfile.objects.filter(user_id=pool.driver_id).first()
        if (
            vehicle is None or driver is None or profile is None
            or vehicle.status != Vehicle.Status.ACTIVE
            or driver.role != UserAccount.Role.DRIVER
            or driver.status != UserAccount.Status.ACTIVE
            or not driver.is_active
            or driver.suspended_at is not None
            or driver.phone_verified_at is None
            or not profile.is_online
            or not _vehicle_preferences_match(ride, vehicle)
        ):
            continue
        memberships = list(PoolMembership.objects.filter(
            pool_id=pool.pk, closed_at__isnull=True,
        ).select_related('ride_request__passenger').order_by('ride_request_id'))
        if not memberships:
            continue
        if is_phase2():
            if not routes_compatible(ride, [item.ride_request for item in memberships], pool):
                continue
        elif not _route_compatible(ride, memberships):
            continue
        if not _pool_gender_compatible(ride, pool, memberships):
            continue
        if not _window_compatible(ride, memberships):
            continue
        if sum(item.seats for item in memberships) + ride.seats > min(vehicle.capacity, pool.capacity_snapshot):
            continue
        if any(not _vehicle_preferences_match(item.ride_request, vehicle) for item in memberships):
            continue
        excluded = PoolMembership.objects.filter(
            ride_request_id=ride.pk,
            pool__vehicle_id=vehicle.pk,
            pool__status=Pool.Status.UNASSIGNED,
        ).exists()
        if not excluded:
            candidates.append(pool.pk)
    return candidates


def _lock_users(user_ids):
    users = list(UserAccount.objects.filter(pk__in=sorted(set(user_ids)))
                 .order_by('pk').select_for_update(no_key=True, of=('self',)))
    return {user.pk: user for user in users}


def _active_members(pool_id):
    return list(PoolMembership.objects.filter(
        pool_id=pool_id, closed_at__isnull=True,
    ).select_related('ride_request').order_by('ride_request_id'))


def _book_into_pool(ride_id, pool_id):
    refs = Pool.objects.filter(pk=pool_id).values('vehicle_id', 'driver_id').first()
    ride_ref = RideRequest.objects.filter(pk=ride_id).values(
        'passenger_id', 'pickup_lat', 'pickup_lng', 'dest_lat', 'dest_lng', 'route_geometry', 'distance_m',
    ).first()
    if refs is None or ride_ref is None:
        return False
    vehicle_id, driver_id = refs['vehicle_id'], refs['driver_id']
    try:
        with transaction.atomic():
            vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(pk=vehicle_id).first()
            if vehicle is None:
                return False
            # Lock the candidate account before Pool/Ride rows, preserving the
            # global Vehicle -> User -> Pool -> Ride order used by suspension.
            users = _lock_users([driver_id, ride_ref['passenger_id']])
            if len(users) != len(set([driver_id, ride_ref['passenger_id']])):
                return False
            pool = Pool.objects.select_for_update(no_key=True, of=('self',)).filter(
                pk=pool_id, vehicle_id=vehicle.pk, driver_id=driver_id,
            ).first()
            if pool is None:
                return False
            ride_ids = list(PoolMembership.objects.filter(
                pool_id=pool.pk, closed_at__isnull=True,
            ).values_list('ride_request_id', flat=True))
            ride_ids = sorted(set(ride_ids + [ride_id]))
            rides = list(RideRequest.objects.filter(pk__in=ride_ids).select_related('passenger').order_by('pk')
                         .select_for_update(no_key=True, of=('self',)))
            rides_by_id = {row.pk: row for row in rides}
            ride = rides_by_id.get(ride_id)
            memberships = list(PoolMembership.objects.filter(
                pool_id=pool.pk, closed_at__isnull=True,
            ).order_by('ride_request_id').select_for_update())
            driver = users[driver_id]
            passenger = users.get(ride.passenger_id) if ride is not None else None
            if (
                ride is None or ride.status != RideRequest.Status.REQUESTED
                or ride.passenger_id != ride_ref['passenger_id']
                or passenger is None or passenger.role != UserAccount.Role.PASSENGER
                or passenger.status != UserAccount.Status.ACTIVE or not passenger.is_active
                or passenger.suspended_at is not None or passenger.phone_verified_at is None
                or PoolMembership.objects.filter(ride_request_id=ride.pk, closed_at__isnull=True).exists()
                or pool.status not in {Pool.Status.OPEN, Pool.Status.ACCEPTED}
                or vehicle.status != Vehicle.Status.ACTIVE
                or driver.status != UserAccount.Status.ACTIVE or not driver.is_active
                or driver.suspended_at is not None
                or driver.phone_verified_at is None
                or not DriverProfile.objects.filter(user_id=driver.pk, is_online=True).exists()
                or not _vehicle_preferences_match(ride, vehicle)
            ):
                return False
            member_rows = [
                type('MemberRef', (), {'ride_request': rides_by_id[m.ride_request_id], 'seats': m.seats})
                for m in memberships if m.ride_request_id in rides_by_id
            ]
            if not member_rows or not _window_compatible(ride, member_rows):
                return False
            route_plan = None
            if is_phase2():
                member_rides = [rides_by_id[item.ride_request_id] for item in memberships]
                if not routes_compatible(ride, member_rides, pool):
                    return False
                route_plan = plan_pool_route(ride, member_rides, pool)
                if route_plan is None:
                    return False
            elif not _route_compatible(ride, member_rows):
                return False
            if not _pool_gender_compatible(ride, pool, member_rows):
                return False
            if any(not _vehicle_preferences_match(item.ride_request, vehicle) for item in member_rows):
                return False
            if sum(item.seats for item in memberships) + ride.seats > min(vehicle.capacity, pool.capacity_snapshot):
                return False
            if PoolMembership.objects.filter(
                ride_request_id=ride.pk, pool__vehicle_id=vehicle.pk, pool__status=Pool.Status.UNASSIGNED,
            ).exists():
                return False

            active_count = len(memberships) + 1
            subtotal, discount, final = fare_poisha(ride.distance_m, active_count)
            new_membership = PoolMembership.objects.create(
                pool_id=pool.pk,
                ride_request_id=ride.pk,
                seats=ride.seats,
                subtotal_poisha=subtotal,
                discount_poisha=discount,
                final_poisha=final,
            )
            if pool.status == Pool.Status.OPEN and active_count >= 2:
                for membership in memberships:
                    member_ride = rides_by_id[membership.ride_request_id]
                    old_subtotal, new_discount, new_final = fare_poisha(member_ride.distance_m, active_count)
                    membership.subtotal_poisha = old_subtotal
                    membership.discount_poisha = new_discount
                    membership.final_poisha = new_final
                    membership.save(update_fields=['subtotal_poisha', 'discount_poisha', 'final_poisha'])
            now = timezone.now()
            previous = ride.status
            ride.status = RideRequest.Status.MATCHED
            ride.updated_at = now
            ride.save(update_fields=['status', 'updated_at'])
            RideStatusHistory.objects.create(
                ride_request_id=ride.pk, pool_id=pool.pk, from_status=previous,
                to_status=ride.status, actor_type=RideStatusHistory.ActorType.SYSTEM,
                changed_by_id=None,
            )
            if pool.status == Pool.Status.ACCEPTED:
                ride.status = RideRequest.Status.ACCEPTED
                ride.updated_at = now
                ride.save(update_fields=['status', 'updated_at'])
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk, pool_id=pool.pk,
                    from_status=RideRequest.Status.MATCHED, to_status=RideRequest.Status.ACCEPTED,
                    actor_type=RideStatusHistory.ActorType.SYSTEM, changed_by_id=None,
                )
                Notification.objects.create(
                    recipient_id=driver.pk, type=Notification.Type.DRIVER_NEW_PASSENGER,
                    pool_id=pool.pk, ride_request_id=ride.pk,
                )
            pool.seats_taken += new_membership.seats
            pool.updated_at = now
            update_fields = ['seats_taken', 'updated_at']
            if route_plan is not None:
                pool.route_geometry = route_plan['geometry']
                pool.route_distance_m = route_plan['distance_m']
                pool.route_stops = route_plan['stops']
                update_fields += ['route_geometry', 'route_distance_m', 'route_stops']
            pool.save(update_fields=update_fields)
            return True
    except IntegrityError:
        # Another matcher may have won the same ride, seat, or vehicle race.
        return False


def _create_pool_for_ride(ride_id):
    ride_ref = RideRequest.objects.filter(pk=ride_id).values('passenger_id', 'pickup_lat', 'pickup_lng').first()
    if ride_ref is None:
        return False
    vehicle_rows = Vehicle.objects.filter(
        status=Vehicle.Status.ACTIVE,
        driver__role=UserAccount.Role.DRIVER,
        driver__status=UserAccount.Status.ACTIVE,
        driver__suspended_at__isnull=True,
        driver__phone_verified_at__isnull=False,
        driver__driverprofile__is_online=True,
    ).exclude(
        pk__in=Pool.objects.filter(status__in=[
            Pool.Status.OPEN, Pool.Status.ACCEPTED, Pool.Status.DRIVER_ARRIVED,
            Pool.Status.STARTED, Pool.Status.INTERRUPTED,
        ]).values('vehicle_id')
    ).order_by('pk')
    ordered_vehicles = list(vehicle_rows.values('pk', 'driver_id', 'capacity', 'vehicle_type', 'ac_type'))
    if is_phase2():
        now = timezone.now()
        viable = []
        for vehicle_ref in ordered_vehicles:
            profile = DriverProfile.objects.filter(user_id=vehicle_ref['driver_id'], is_online=True).first()
            if (
                profile is None or profile.online_snapshot_at is None
                or profile.online_snapshot_at < now - timedelta(minutes=2)
                or profile.online_snapshot_at > now
                or profile.online_snapshot_lat is None or profile.online_snapshot_lng is None
            ):
                continue
            distance = haversine_metres(
                float(ride_ref['pickup_lat']), float(ride_ref['pickup_lng']),
                float(profile.online_snapshot_lat), float(profile.online_snapshot_lng),
            )
            if distance <= 5000:
                viable.append((distance, vehicle_ref['pk'], vehicle_ref))
        ordered_vehicles = [item[2] for item in sorted(viable)[:3]]
    for vehicle_ref in ordered_vehicles:
        if ride_ref['passenger_id'] == vehicle_ref['driver_id']:
            continue
        try:
            with transaction.atomic():
                vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=vehicle_ref['pk'], status=Vehicle.Status.ACTIVE,
                ).first()
                if vehicle is None:
                    continue
                users = _lock_users([vehicle.driver_id, ride_ref['passenger_id']])
                if len(users) != len(set([vehicle.driver_id, ride_ref['passenger_id']])):
                    continue
                driver = users[vehicle.driver_id]
                profile = DriverProfile.objects.select_for_update().filter(user_id=driver.pk, is_online=True).first()
                if (
                    driver.status != UserAccount.Status.ACTIVE or not driver.is_active or driver.suspended_at is not None
                    or driver.phone_verified_at is None
                    or profile is None
                    or Pool.objects.filter(vehicle_id=vehicle.pk, status__in=[
                        Pool.Status.OPEN, Pool.Status.ACCEPTED, Pool.Status.DRIVER_ARRIVED,
                        Pool.Status.STARTED, Pool.Status.INTERRUPTED,
                    ]).exists()
                ):
                    continue
                if is_phase2() and (
                    profile.online_snapshot_at is None
                    or profile.online_snapshot_at < timezone.now() - timedelta(minutes=2)
                    or profile.online_snapshot_at > timezone.now()
                    or profile.online_snapshot_lat is None or profile.online_snapshot_lng is None
                    or haversine_metres(
                        float(ride_ref['pickup_lat']), float(ride_ref['pickup_lng']),
                        float(profile.online_snapshot_lat), float(profile.online_snapshot_lng),
                    ) > 5000
                ):
                    continue
                ride = RideRequest.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=ride_id, status=RideRequest.Status.REQUESTED,
                ).first()
                passenger = users.get(ride.passenger_id) if ride is not None else None
                if (
                    ride is None or ride.passenger_id != ride_ref['passenger_id']
                    or passenger is None or passenger.role != UserAccount.Role.PASSENGER
                    or passenger.status != UserAccount.Status.ACTIVE or not passenger.is_active
                    or passenger.suspended_at is not None or passenger.phone_verified_at is None
                    or (ride.pool_preference == 'FEMALE_ONLY' and passenger.gender != UserAccount.Gender.FEMALE)
                    or PoolMembership.objects.filter(ride_request_id=ride.pk, closed_at__isnull=True).exists()
                    or not _vehicle_preferences_match(ride, vehicle)
                    or PoolMembership.objects.filter(
                        ride_request_id=ride.pk, pool__vehicle_id=vehicle.pk,
                        pool__status=Pool.Status.UNASSIGNED,
                    ).exists()
                ):
                    continue
                pool = Pool.objects.create(
                    vehicle_id=vehicle.pk, driver_id=driver.pk, status=Pool.Status.OPEN,
                    capacity_snapshot=vehicle.capacity, seats_taken=ride.seats,
                    female_only=(ride.pool_preference == 'FEMALE_ONLY'),
                    route_geometry=ride.route_geometry if is_phase2() else None,
                    route_distance_m=ride.distance_m if is_phase2() else None,
                    route_stops=([
                        {'kind': 'PICKUP', 'ride_id': str(ride.pk), 'latitude': float(ride.pickup_lat), 'longitude': float(ride.pickup_lng)},
                        {'kind': 'DROPOFF', 'ride_id': str(ride.pk), 'latitude': float(ride.dest_lat), 'longitude': float(ride.dest_lng)},
                    ] if is_phase2() else None),
                )
                if is_phase2():
                    profile.online_snapshot_lat = None
                    profile.online_snapshot_lng = None
                    profile.online_snapshot_at = None
                    profile.save(update_fields=['online_snapshot_lat', 'online_snapshot_lng', 'online_snapshot_at'])
                subtotal, discount, final = fare_poisha(ride.distance_m, 1)
                membership = PoolMembership.objects.create(
                    pool_id=pool.pk, ride_request_id=ride.pk, seats=ride.seats,
                    subtotal_poisha=subtotal, discount_poisha=discount, final_poisha=final,
                )
                previous = ride.status
                ride.status = RideRequest.Status.MATCHED
                ride.updated_at = timezone.now()
                ride.save(update_fields=['status', 'updated_at'])
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk, pool_id=pool.pk, from_status=previous,
                    to_status=ride.status, actor_type=RideStatusHistory.ActorType.SYSTEM,
                    changed_by_id=None,
                )
                Notification.objects.create(
                    recipient_id=driver.pk, type=Notification.Type.DRIVER_POOL_ASSIGNED,
                    pool_id=pool.pk,
                )
                return True
        except IntegrityError:
            continue
    return False


def match_ride(ride_id):
    ride = RideRequest.objects.filter(pk=ride_id, status=RideRequest.Status.REQUESTED).first()
    if ride is None:
        return None
    for pool_id in find_compatible(ride):
        if _book_into_pool(ride.pk, pool_id):
            return pool_id
    if _create_pool_for_ride(ride.pk):
        return PoolMembership.objects.filter(
            ride_request_id=ride.pk, closed_at__isnull=True,
        ).values_list('pool_id', flat=True).first()
    return None


def match_waiting(*, limit=None):
    """Retry queued requests in server queue order; each booking has its own transaction."""
    waiting = RideRequest.objects.filter(status=RideRequest.Status.REQUESTED)
    if not is_phase2():
        waiting = waiting.filter(pickup_zone__isnull=False, destination_zone__isnull=False)
    ids = waiting.order_by('queued_at', 'pk').values_list('pk', flat=True)
    if limit is not None:
        ids = ids[:limit]
    results = []
    for ride_id in ids:
        try:
            pool_id = match_ride(ride_id)
        except Exception:
            logger.exception('Matching attempt failed for ride %s', ride_id)
            continue
        if pool_id is not None:
            results.append((ride_id, pool_id))
    return results


def schedule_matching(*, ride_id=None):
    """Schedule best-effort matching after the caller's business transaction commits."""
    def run():
        try:
            if ride_id is not None:
                match_ride(ride_id)
            match_waiting()
        except Exception:
            logger.exception('Post-commit matching attempt failed')

    transaction.on_commit(run)
