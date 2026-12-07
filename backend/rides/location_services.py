"""Assignment-scoped GPS updates, live reads and individualized ETAs."""

from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import NotFound

from accounts.models import DriverProfile, UserAccount
from locations.api import LocationProviderUnavailable, InvalidProviderResponse
from .models import Pool, PoolMembership, RideLocationSample, RideRequest
from .phase2 import route
from vehicles.models import Vehicle


ACTIVE_GPS_POOL = {
    Pool.Status.ACCEPTED, Pool.Status.DRIVER_ARRIVED,
    Pool.Status.STARTED, Pool.Status.INTERRUPTED,
}
ACTIVE_GPS_RIDE = {
    RideRequest.Status.ACCEPTED, RideRequest.Status.DRIVER_ARRIVED,
    RideRequest.Status.STARTED, RideRequest.Status.INTERRUPTED,
}
GPS_MAX_AGE = timedelta(seconds=15)
GPS_MAX_FUTURE = timedelta(seconds=5)
GPS_MAX_ACCURACY_M = 100
GPS_FRESHNESS = timedelta(seconds=30)
ETA_THROTTLE = timedelta(seconds=15)


def _round_coordinate(value):
    return Decimal(str(value)).quantize(Decimal('0.00001'), rounding=ROUND_HALF_UP)


def update_pool_location(*, pool_id, driver_id, latitude, longitude, accuracy_m, sampled_at):
    now = timezone.now()
    if sampled_at < now - GPS_MAX_AGE or sampled_at > now + GPS_MAX_FUTURE:
        raise ValueError('Location sample is stale or has a future device timestamp.')
    if accuracy_m <= 0 or accuracy_m > GPS_MAX_ACCURACY_M:
        raise ValueError('Location accuracy must be greater than 0 and at most 100 metres.')
    refs = Pool.objects.filter(pk=pool_id).values('vehicle_id', 'driver_id').first()
    if refs is None or refs['driver_id'] != driver_id:
        raise NotFound()
    with transaction.atomic():
        vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(pk=refs['vehicle_id']).first()
        if vehicle is None:
            raise NotFound()
        driver = UserAccount.objects.select_for_update(no_key=True, of=('self',)).filter(pk=driver_id).first()
        if driver is None or driver.role != UserAccount.Role.DRIVER:
            raise NotFound()
        pool = Pool.objects.select_for_update(no_key=True, of=('self',)).filter(
            pk=pool_id, driver_id=driver.pk,
        ).first()
        if pool is None or pool.status not in ACTIVE_GPS_POOL:
            raise NotFound()
        memberships = list(PoolMembership.objects.filter(
            pool_id=pool.pk, closed_at__isnull=True,
        ).order_by('ride_request_id'))
        ride_ids = [row.ride_request_id for row in memberships]
        rides = list(RideRequest.objects.select_for_update(no_key=True, of=('self',)).filter(
            pk__in=ride_ids, status__in=ACTIVE_GPS_RIDE,
        ).order_by('pk'))
        if not rides:
            raise NotFound()
        latest = RideLocationSample.objects.filter(
            pool_id=pool.pk,
        ).order_by('-device_sampled_at', '-sequence').first()
        if latest is not None and sampled_at <= latest.device_sampled_at:
            raise ValueError('Out-of-order location sample.')
        lat, lng = _round_coordinate(latitude), _round_coordinate(longitude)
        for ride in rides:
            latest_ride = RideLocationSample.objects.filter(ride_request_id=ride.pk).order_by('-sequence').first()
            sequence = latest_ride.sequence + 1 if latest_ride else 1
            RideLocationSample.objects.create(
                ride_request=ride, pool=pool, driver=driver,
                latitude=lat, longitude=lng, accuracy_m=Decimal(str(accuracy_m)),
                device_sampled_at=sampled_at, sequence=sequence, received_at=now,
            )
        return {'pool_id': str(pool.pk), 'updated_rides': len(rides), 'received_at': now}


def _latest_sample(pool_id):
    return RideLocationSample.objects.filter(pool_id=pool_id).order_by('-received_at', '-pk').first()


def pool_etas(pool, latest):
    """Cache a single multi-waypoint OSRM estimate per assigned pool update."""
    now = timezone.now()
    cache_key = f'choloshares:eta:pool:{pool.pk}'
    cached = cache.get(cache_key)
    active = list(PoolMembership.objects.filter(
        pool_id=pool.pk, closed_at__isnull=True,
    ).select_related('ride_request').order_by('ride_request_id'))
    stops = pool.route_stops or []
    ordered = []
    status_by_id = {str(item.ride_request_id): item.ride_request.status for item in active}
    for stop in stops:
        ride_id = stop.get('ride_id')
        state = status_by_id.get(ride_id)
        if not state:
            continue
        if stop.get('kind') == 'PICKUP' and state == RideRequest.Status.ACCEPTED:
            ordered.append(stop)
        elif stop.get('kind') == 'DROPOFF' and state == RideRequest.Status.STARTED:
            ordered.append(stop)
    state_signature = tuple(
        (stop.get('ride_id'), stop.get('kind'), status_by_id.get(stop.get('ride_id')))
        for stop in ordered
    )
    if (
        cached and cached.get('state_signature') == state_signature
        and cached.get('sample_id') == latest.pk
        and now - cached['calculated_at'] <= GPS_FRESHNESS
    ):
        return cached['etas']
    if (
        cached and cached.get('state_signature') == state_signature
        and now - cached['calculated_at'] < ETA_THROTTLE
        and now - cached['calculated_at'] <= GPS_FRESHNESS
    ):
        return cached['etas']
    if not ordered:
        cache.set(cache_key, {
            'sample_id': latest.pk, 'state_signature': state_signature,
            'calculated_at': now, 'etas': {},
        }, timeout=30)
        return {}
    points = [(float(latest.latitude), float(latest.longitude))] + [
        (float(stop['latitude']), float(stop['longitude'])) for stop in ordered
    ]
    try:
        result = route(points, retries=False)
    except Exception:
        cache.set(cache_key, {
            'sample_id': latest.pk, 'state_signature': state_signature,
            'calculated_at': now, 'etas': {},
        }, timeout=30)
        return {}
    legs = result.get('legs', [])
    if len(legs) != len(ordered):
        cache.set(cache_key, {
            'sample_id': latest.pk, 'state_signature': state_signature,
            'calculated_at': now, 'etas': {},
        }, timeout=30)
        return {}
    cumulative_s = 0
    etas = {}
    for stop, leg in zip(ordered, legs):
        duration = leg.get('duration') if isinstance(leg, dict) else None
        if isinstance(duration, (int, float)) and duration >= 0:
            cumulative_s += int(round(duration))
            etas[stop['ride_id']] = {
                'kind': 'PICKUP' if stop['kind'] == 'PICKUP' else 'DESTINATION',
                'minutes': int((cumulative_s + 30) // 60),
                'calculated_at': now,
            }
    cache.set(cache_key, {
        'sample_id': latest.pk, 'state_signature': state_signature,
        'calculated_at': now, 'etas': etas,
    }, timeout=30)
    return etas


def live_trip_position(ride):
    membership = PoolMembership.objects.filter(
        ride_request_id=ride.pk,
    ).order_by('-joined_at').first()
    if membership is None:
        return None, None
    sample = _latest_sample(membership.pool_id)
    if sample is None or timezone.now() - sample.received_at > GPS_FRESHNESS:
        return None, None
    pool = Pool.objects.filter(pk=membership.pool_id).first()
    if pool is None:
        return None, None
    etas = pool_etas(pool, sample).get(str(ride.pk))
    return {
        'latitude': float(sample.latitude),
        'longitude': float(sample.longitude),
        'accuracy_m': float(sample.accuracy_m),
        'updated_at': sample.received_at,
    }, etas


def completion_location_flag(ride, *, now=None):
    now = now or timezone.now()
    membership = PoolMembership.objects.filter(
        ride_request_id=ride.pk,
    ).order_by('-joined_at').first()
    if membership is None:
        return 'LOCATION_UNVERIFIED'
    sample = RideLocationSample.objects.filter(
        ride_request_id=ride.pk,
    ).order_by('-device_sampled_at', '-sequence').first()
    if (
        sample is None or now - sample.received_at > timedelta(seconds=15)
        or sample.device_sampled_at > now + GPS_MAX_FUTURE
        or ride.dest_lat is None or ride.dest_lng is None
    ):
        return 'LOCATION_UNVERIFIED'
    from .phase2 import haversine_metres
    if haversine_metres(
        float(sample.latitude), float(sample.longitude),
        float(ride.dest_lat), float(ride.dest_lng),
    ) > 500:
        return 'DRIVER_FAR_FROM_DESTINATION'
    return None
