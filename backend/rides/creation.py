"""Transactional Passenger ride-request creation for the Phase 1 corridor."""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import UserAccount
from .geo import PointOutsideCorridor, ZoneCentersUnavailable, corridor_distance_metres, snap_zone
from .matching import fare_poisha, schedule_matching
from .models import ACTIVE_RIDE_STATUSES, RideRequest, RideStatusHistory
from .phase2 import (
    PointOutsideServiceArea, RouteUnavailable, ServiceAreaUnavailable,
    is_phase2, route as routed_trip, validate_point_in_service_area,
)


class RideCreationUnavailable(Exception):
    pass


class RidePointOutsideCorridor(Exception):
    pass


class RideServiceAreaUnavailable(Exception):
    pass


class RideRoutingUnavailable(Exception):
    pass


def estimate_ride_distance(*, pickup, destination):
    """Resolve the same authoritative distance snapshot used for ride creation."""
    if is_phase2():
        try:
            validate_point_in_service_area(pickup['latitude'], pickup['longitude'])
            validate_point_in_service_area(destination['latitude'], destination['longitude'])
        except ServiceAreaUnavailable as exc:
            raise RideServiceAreaUnavailable() from exc
        except PointOutsideServiceArea as exc:
            raise RidePointOutsideCorridor() from exc
        try:
            route_data = routed_trip([
                (pickup['latitude'], pickup['longitude']),
                (destination['latitude'], destination['longitude']),
            ])
        except RouteUnavailable as exc:
            raise RideRoutingUnavailable() from exc
        return None, None, route_data['distance_m'], route_data

    try:
        pickup_zone = snap_zone(pickup['latitude'], pickup['longitude'])
        destination_zone = snap_zone(destination['latitude'], destination['longitude'])
    except ZoneCentersUnavailable as exc:
        raise RideCreationUnavailable() from exc
    except PointOutsideCorridor as exc:
        raise RidePointOutsideCorridor() from exc
    if pickup_zone == destination_zone:
        raise RidePointOutsideCorridor()
    return pickup_zone, destination_zone, corridor_distance_metres(pickup_zone, destination_zone), None


def estimate_fare_distance(*, pickup, destination):
    """Use OSRM for a fare preview without applying ride-submission policy checks."""
    try:
        return routed_trip([
            (pickup['latitude'], pickup['longitude']),
            (destination['latitude'], destination['longitude']),
        ])
    except RouteUnavailable as exc:
        raise RideRoutingUnavailable() from exc


def create_ride_request(
    *, passenger_id, pickup, destination, seats, vehicle_preference,
    ac_preference, pool_preference, payment_method, share_phone,
):
    pickup_zone, destination_zone, distance_m, route_data = estimate_ride_distance(
        pickup=pickup,
        destination=destination,
    )
    route_duration_s = route_data['duration_s'] if route_data else None
    route_geometry = route_data['geometry'] if route_data else None
    # The solo estimate is derived from the immutable distance snapshot.
    fare_poisha(distance_m, 1)
    now = timezone.now()
    try:
        with transaction.atomic():
            passenger = UserAccount.objects.select_for_update(no_key=True, of=('self',)).filter(
                pk=passenger_id,
            ).first()
            if passenger is None or passenger.role != UserAccount.Role.PASSENGER:
                return None, 'NOT_FOUND'
            if (
                passenger.status != UserAccount.Status.ACTIVE
                or passenger.suspended_at is not None
                or not passenger.is_active
                or passenger.phone_verified_at is None
            ):
                return None, 'FORBIDDEN'
            if (
                pool_preference == 'FEMALE_ONLY'
                and passenger.gender != UserAccount.Gender.FEMALE
            ):
                return None, 'INELIGIBLE_POOL_PREFERENCE'
            if pool_preference not in {'ANY', 'FEMALE_ONLY'}:
                return None, 'INELIGIBLE_POOL_PREFERENCE'
            if RideRequest.objects.filter(
                passenger_id=passenger.pk,
                status__in=ACTIVE_RIDE_STATUSES,
            ).exists():
                return None, 'CONFLICT'
            ride = RideRequest.objects.create(
                passenger_id=passenger.pk,
                status=RideRequest.Status.REQUESTED,
                seats=seats,
                pickup_zone=pickup_zone,
                destination_zone=destination_zone,
                pickup_lat=Decimal(str(pickup['latitude'])),
                pickup_lng=Decimal(str(pickup['longitude'])),
                dest_lat=Decimal(str(destination['latitude'])),
                dest_lng=Decimal(str(destination['longitude'])),
                pickup_address=pickup.get('address', ''),
                destination_address=destination.get('address', ''),
                distance_m=distance_m,
                route_duration_s=route_duration_s,
                route_geometry=route_geometry,
                vehicle_preference=vehicle_preference,
                ac_preference=ac_preference,
                pool_preference=pool_preference,
                payment_method=payment_method,
                share_phone=share_phone,
                requested_at=now,
                queued_at=now,
                updated_at=now,
            )
            RideStatusHistory.objects.create(
                ride_request=ride,
                from_status=None,
                to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.PASSENGER,
                changed_by=passenger,
            )
            # PoolMembership snapshots the final allocation when matching assigns.
            schedule_matching(ride_id=ride.pk)
            return ride, 'OK'
    except IntegrityError:
        # Covers the database-enforced one-active-ride race.
        return None, 'CONFLICT'
