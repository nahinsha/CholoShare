"""Transactional Passenger ride-request creation for the Phase 1 corridor."""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import UserAccount
from .geo import PointOutsideCorridor, ZoneCentersUnavailable, corridor_distance_metres, snap_zone
from .matching import fare_poisha, schedule_matching
from .models import ACTIVE_RIDE_STATUSES, RideRequest


class RideCreationUnavailable(Exception):
    pass


class RidePointOutsideCorridor(Exception):
    pass


def create_ride_request(
    *, passenger_id, pickup, destination, seats, vehicle_preference,
    ac_preference, pool_preference, payment_method, share_phone,
):
    try:
        pickup_zone = snap_zone(pickup['latitude'], pickup['longitude'])
        destination_zone = snap_zone(destination['latitude'], destination['longitude'])
    except ZoneCentersUnavailable as exc:
        raise RideCreationUnavailable() from exc
    except PointOutsideCorridor as exc:
        raise RidePointOutsideCorridor() from exc
    if pickup_zone == destination_zone:
        raise RidePointOutsideCorridor()
    distance_m = corridor_distance_metres(pickup_zone, destination_zone)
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
                vehicle_preference=vehicle_preference,
                ac_preference=ac_preference,
                pool_preference=pool_preference,
                payment_method=payment_method,
                share_phone=share_phone,
                requested_at=now,
                queued_at=now,
                updated_at=now,
            )
            # PoolMembership snapshots the final allocation when matching assigns.
            schedule_matching(ride_id=ride.pk)
            return ride, 'OK'
    except IntegrityError:
        # Covers the database-enforced one-active-ride race.
        return None, 'CONFLICT'
