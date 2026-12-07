from datetime import timezone as datetime_timezone

from django.db.models import OuterRef, Q, Subquery
from rest_framework.exceptions import NotFound
from rest_framework.views import APIView

from accounts.models import DriverProfile, UserAccount
from api.exceptions import ContractError
from api.pagination import cursor_page
from api.permissions import (
    FULL,
    TRIP_RESOLUTION,
    ContractAccessPermission,
    access_mode,
    can_resolve_ride,
    qualifying_ride_queryset,
)
from api.responses import success
from safety.models import EmergencyCompletionProposal, EmergencyReport, EmergencyReportRide
from vehicles.models import Vehicle

from .models import NON_TERMINAL_POOL_STATUSES, Pool, PoolMembership, RideRequest


TERMINAL_RIDE_STATUSES = {RideRequest.Status.COMPLETED, RideRequest.Status.CANCELLED}
PHONE_VISIBLE_RIDE_STATUSES = {
    RideRequest.Status.ACCEPTED,
    RideRequest.Status.DRIVER_ARRIVED,
    RideRequest.Status.STARTED,
    RideRequest.Status.INTERRUPTED,
}


def _timestamp(value):
    if value is None:
        return None
    return value.astimezone(datetime_timezone.utc).isoformat().replace('+00:00', 'Z')


def _validate_collection_query(request):
    allowed = {'cursor', 'limit'}
    if set(request.query_params) - allowed or any(
        len(request.query_params.getlist(key)) != 1 for key in request.query_params
    ):
        raise ContractError(
            'The request contains unsupported query parameters.',
            code='VALIDATION_ERROR',
            fields={'query_params': ['Only one cursor and one limit may be supplied.']},
        )


def _validate_detail_query(request):
    if request.query_params:
        raise ContractError(
            'This resource does not accept query parameters.',
            code='VALIDATION_ERROR',
            fields={'query_params': ['Query parameters are not accepted.']},
        )


def _ride_queryset(user):
    if user.role == UserAccount.Role.PASSENGER:
        queryset = RideRequest.objects.filter(passenger_id=user.pk)
    else:
        latest_membership = PoolMembership.objects.filter(
            ride_request_id=OuterRef('pk'),
        ).order_by('-joined_at', '-pk')
        queryset = RideRequest.objects.annotate(
            _latest_pool_driver_id=Subquery(latest_membership.values('pool__driver_id')[:1]),
            _latest_membership_closed_at=Subquery(latest_membership.values('closed_at')[:1]),
        ).filter(
            _latest_pool_driver_id=user.pk,
        ).filter(
            Q(_latest_membership_closed_at__isnull=True)
            | Q(status__in=TERMINAL_RIDE_STATUSES)
        )

    if access_mode(user) == TRIP_RESOLUTION:
        resolving_ids = qualifying_ride_queryset(user).values('pk')
        if user.role == UserAccount.Role.DRIVER:
            # A restricted Driver may still need to view/collect payment for a
            # completed member ride in the same pool that remains resolving.
            completed_ids = RideRequest.objects.filter(
                status=RideRequest.Status.COMPLETED,
                poolmembership__pool__driver_id=user.pk,
                poolmembership__pool__status__in=[Pool.Status.STARTED, Pool.Status.INTERRUPTED],
            ).values('pk')
            queryset = queryset.filter(Q(pk__in=resolving_ids) | Q(pk__in=completed_ids))
        else:
            queryset = queryset.filter(pk__in=resolving_ids)
    return queryset.distinct()


def _ride_list_item(ride):
    # The collection projection contains only the subject's own ride facts.
    return {
        'id': str(ride.pk),
        'status': ride.status,
        'seats': ride.seats,
        'requested_at': _timestamp(ride.requested_at),
    }


def _latest_membership(ride):
    return PoolMembership.objects.select_related('pool').filter(
        ride_request_id=ride.pk,
    ).order_by('-joined_at', '-pk').first()


def _driver_may_view_resolving_ride(user, ride, membership):
    return can_resolve_ride(user, ride) or bool(
        ride.status == RideRequest.Status.COMPLETED
        and membership is not None
        and membership.pool.driver_id == user.pk
        and membership.pool.status in {Pool.Status.STARTED, Pool.Status.INTERRUPTED}
    )


def _location_fields(ride):
    if ride.status in TERMINAL_RIDE_STATUSES:
        return {}
    if ride.pickup_lat is None or ride.pickup_lng is None:
        return {}
    if ride.dest_lat is None or ride.dest_lng is None:
        return {}
    return {
        'pickup': {
            'latitude': float(ride.pickup_lat),
            'longitude': float(ride.pickup_lng),
            'address': ride.pickup_address,
        },
        'destination': {
            'latitude': float(ride.dest_lat),
            'longitude': float(ride.dest_lng),
            'address': ride.destination_address,
        },
    }


def _vehicle_projection(vehicle):
    if vehicle is None:
        return None
    return {
        'name': vehicle.model_name,
        'type': vehicle.vehicle_type,
        'capacity': vehicle.capacity,
    }


def _driver_projection(user, vehicle, *, show_phone):
    result = {
        'name': user.full_name,
        'vehicle': _vehicle_projection(vehicle),
    }
    if show_phone:
        result['phone_number'] = user.phone
    return result


def _passenger_fare(membership, ride):
    if membership is None:
        return None
    fare = {
        'subtotal_poisha': membership.subtotal_poisha,
        'discount_poisha': membership.discount_poisha,
        'final_poisha': membership.final_poisha,
        'payment_status': membership.payment_status,
    }
    if ride.status == RideRequest.Status.COMPLETED:
        fare['amount_due_poisha'] = membership.final_poisha
    elif ride.status == RideRequest.Status.CANCELLED:
        fare['amount_due_poisha'] = 0
    return fare


def _driver_fare(membership):
    if membership is None:
        return None
    return {
        'final_poisha': membership.final_poisha,
        'payment_status': membership.payment_status,
    }


def _active_copassengers(membership, *, exclude_passenger_id):
    if membership is None or membership.closed_at is not None:
        return []
    members = PoolMembership.objects.filter(
        pool_id=membership.pool_id,
        closed_at__isnull=True,
    ).exclude(ride_request__passenger_id=exclude_passenger_id).select_related(
        'ride_request__passenger'
    ).order_by('ride_request_id')
    return [
        {
            'passenger_name': member.ride_request.passenger.full_name,
            'seats': member.seats,
        }
        for member in members
    ]


def _pending_proposal_id(ride):
    return EmergencyCompletionProposal.objects.filter(
        ride_request_id=ride.pk,
        status=EmergencyCompletionProposal.Status.PENDING,
    ).values_list('pk', flat=True).first()


def _ride_detail_for_passenger(ride, membership):
    pending_proposal_id = _pending_proposal_id(ride)
    emergency_report_ids = EmergencyReportRide.objects.filter(
        ride_request_id=ride.pk,
    ).values_list('emergency_report_id', flat=True)
    emergency_reports = EmergencyReport.objects.filter(
        pk__in=emergency_report_ids,
    ).order_by('created_at', 'pk')
    data = {
        'id': str(ride.pk),
        'status': ride.status,
        'seats': ride.seats,
        'requested_at': _timestamp(ride.requested_at),
        'payment_method': ride.payment_method,
        'locations_cleared_at': _timestamp(ride.locations_cleared_at),
        'fare': _passenger_fare(membership, ride),
        'completion_proposal_status': (
            EmergencyCompletionProposal.Status.PENDING if pending_proposal_id else None
        ),
        'pending_completion_proposal_id': (
            str(pending_proposal_id) if pending_proposal_id is not None else None
        ),
        'complaint_pool_ids': [
            str(pool_id) for pool_id in PoolMembership.objects.filter(
                ride_request_id=ride.pk,
            ).order_by('joined_at', 'pk').values_list('pool_id', flat=True)
        ],
        'co_passengers': _active_copassengers(
            membership, exclude_passenger_id=ride.passenger_id,
        ),
        # The Passenger may see report categories linked to their own ride;
        # report descriptions remain Driver-only.
        'emergency_reports': [{
            'category': report.category,
            'status': 'RESOLVED' if report.resolved_at is not None else 'OPEN',
            'created_at': _timestamp(report.created_at),
        } for report in emergency_reports],
    }
    data.update(_location_fields(ride))

    if membership is not None and (
        membership.closed_at is None
        or ride.status in TERMINAL_RIDE_STATUSES
    ):
        driver = UserAccount.objects.filter(pk=membership.pool.driver_id).first()
        vehicle = Vehicle.objects.filter(pk=membership.pool.vehicle_id).first()
        if driver is not None:
            data['driver'] = _driver_projection(
                driver,
                vehicle,
                show_phone=(
                    membership.closed_at is None
                    and ride.status in PHONE_VISIBLE_RIDE_STATUSES
                    and ride.status not in TERMINAL_RIDE_STATUSES
                ),
            )
            if membership.closed_at is None and ride.status in PHONE_VISIBLE_RIDE_STATUSES | {
                RideRequest.Status.INTERRUPTED,
            }:
                from .location_services import live_trip_position
                location, eta = live_trip_position(ride)
                if location is not None:
                    data['driver']['location'] = {
                        'latitude': location['latitude'],
                        'longitude': location['longitude'],
                        'accuracy_m': location['accuracy_m'],
                        'updated_at': _timestamp(location['updated_at']),
                    }
                if eta is not None:
                    data['eta'] = eta
    return data


def _ride_detail_for_driver(ride, membership):
    pending_proposal_id = _pending_proposal_id(ride)
    data = {
        'id': str(ride.pk),
        'status': ride.status,
        'seats': ride.seats,
        'requested_at': _timestamp(ride.requested_at),
        'passenger_name': ride.passenger.full_name,
        'fare': _driver_fare(membership),
        'completion_proposal_status': (
            EmergencyCompletionProposal.Status.PENDING
            if pending_proposal_id else None
        ),
        'pending_completion_proposal_id': (
            str(pending_proposal_id) if pending_proposal_id is not None else None
        ),
    }
    data.update(_location_fields(ride))
    if (
        membership is not None
        and ride.share_phone
        and ride.status in PHONE_VISIBLE_RIDE_STATUSES
        and ride.status not in TERMINAL_RIDE_STATUSES
    ):
        data['passenger_phone_number'] = ride.passenger.phone
    return data


class RideListView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def get(self, request):
        _validate_collection_query(request)
        rides, next_cursor = cursor_page(
            _ride_queryset(request.user),
            request,
            timestamp_field='requested_at',
        )
        return success(
            [_ride_list_item(ride) for ride in rides],
            meta={'next_cursor': next_cursor},
        )


class RideDetailView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def get(self, request, ride_id):
        _validate_detail_query(request)
        mode = access_mode(request.user)
        ride = RideRequest.objects.select_related('passenger').filter(pk=ride_id).first()
        if ride is None:
            raise NotFound()

        membership = _latest_membership(ride)
        if request.user.role == UserAccount.Role.PASSENGER:
            if ride.passenger_id == request.user.pk:
                if mode == TRIP_RESOLUTION and not can_resolve_ride(request.user, ride):
                    raise NotFound()
                if (
                    membership is not None
                    and membership.closed_at is not None
                    and ride.status not in TERMINAL_RIDE_STATUSES
                ):
                    membership = None
                return success(_ride_detail_for_passenger(ride, membership))

            # A co-passenger may see only another member's name and seats while
            # both memberships remain active in the same active pool.
            own_membership = PoolMembership.objects.filter(
                ride_request__passenger_id=request.user.pk,
                closed_at__isnull=True,
                pool__status__in=NON_TERMINAL_POOL_STATUSES,
            ).order_by('-joined_at', '-pk').first()
            other_membership = PoolMembership.objects.filter(
                ride_request_id=ride.pk,
                closed_at__isnull=True,
                pool__status__in=NON_TERMINAL_POOL_STATUSES,
            ).select_related('ride_request__passenger').first()
            if (
                own_membership is None
                or other_membership is None
                or own_membership.pool_id != other_membership.pool_id
                or (mode == TRIP_RESOLUTION and not can_resolve_ride(request.user, own_membership.ride_request))
            ):
                raise NotFound()
            return success({
                'passenger_name': other_membership.ride_request.passenger.full_name,
                'seats': other_membership.seats,
            })

        if (
            membership is None
            or membership.pool.driver_id != request.user.pk
            or (
                membership.closed_at is not None
                and ride.status not in TERMINAL_RIDE_STATUSES
            )
        ):
            raise NotFound()
        if mode == TRIP_RESOLUTION and not _driver_may_view_resolving_ride(request.user, ride, membership):
            raise NotFound()
        return success(_ride_detail_for_driver(ride, membership))


def _pool_queryset_for_driver(user, *, mode=FULL):
    if mode == TRIP_RESOLUTION:
        return Pool.objects.filter(
            driver_id=user.pk,
            status__in=[Pool.Status.STARTED, Pool.Status.INTERRUPTED],
            pk__in=PoolMembership.objects.filter(
                ride_request_id__in=qualifying_ride_queryset(user).values('pk'),
                closed_at__isnull=True,
            ).values('pool_id'),
        )
    profile = DriverProfile.objects.filter(user_id=user.pk, is_online=True).first()
    pools = Pool.objects.filter(
        driver_id=user.pk,
        status__in=NON_TERMINAL_POOL_STATUSES,
    )
    if profile is None:
        # Going offline stops new assignment but does not remove access to a
        # trip already in progress or its pool-scoped GPS update flow.
        return pools.filter(status__in=[Pool.Status.STARTED, Pool.Status.INTERRUPTED])
    return pools


def _pool_list_item(pool):
    return {
        'id': str(pool.pk),
        'status': pool.status,
        'created_at': _timestamp(pool.created_at),
    }


def _pool_passenger_membership(user, pool):
    return PoolMembership.objects.filter(
        pool_id=pool.pk,
        ride_request__passenger_id=user.pk,
        closed_at__isnull=True,
    ).select_related('ride_request').first()


def _pool_authorized(user, pool, *, mode):
    if user.role == UserAccount.Role.DRIVER:
        if pool.driver_id != user.pk:
            return False
        if mode == TRIP_RESOLUTION:
            return (
                pool.status in {Pool.Status.STARTED, Pool.Status.INTERRUPTED}
                and qualifying_ride_queryset(user).filter(
                    poolmembership__pool_id=pool.pk,
                ).exists()
            )
        return True
    membership = _pool_passenger_membership(user, pool)
    if membership is None:
        return False
    if mode == TRIP_RESOLUTION:
        return (
            pool.status in {Pool.Status.STARTED, Pool.Status.INTERRUPTED}
            and can_resolve_ride(user, membership.ride_request)
        )
    return True


def _pool_detail_projection(user, pool):
    data = {
        'id': str(pool.pk),
        'status': pool.status,
        'seats_taken': pool.seats_taken,
        'capacity_snapshot': pool.capacity_snapshot,
        'created_at': _timestamp(pool.created_at),
    }
    if user.role == UserAccount.Role.PASSENGER:
        membership = _pool_passenger_membership(user, pool)
        if membership is not None:
            data['own_seats'] = membership.seats
            data['own_fare'] = _passenger_fare(membership, membership.ride_request)
        driver = UserAccount.objects.filter(pk=pool.driver_id).first()
        vehicle = Vehicle.objects.filter(pk=pool.vehicle_id).first()
        if driver is not None:
            data['driver'] = _driver_projection(
                driver,
                vehicle,
                show_phone=(
                    membership is not None
                    and membership.ride_request.status in PHONE_VISIBLE_RIDE_STATUSES
                ),
            )
    return data


def _pool_member_item(user, pool, membership):
    ride = membership.ride_request
    if user.role == UserAccount.Role.PASSENGER:
        if ride.passenger_id == user.pk:
            return {
                'ride_id': str(ride.pk),
                'passenger_name': ride.passenger.full_name,
                'seats': membership.seats,
                'fare': _passenger_fare(membership, ride),
            }
        return {
            'passenger_name': ride.passenger.full_name,
            'seats': membership.seats,
        }

    item = {
        'ride_id': str(ride.pk),
        'ride_status': ride.status,
        'passenger_name': ride.passenger.full_name,
        'seats': membership.seats,
        'fare': _driver_fare(membership),
    }
    if membership.closed_at is None and ride.status not in TERMINAL_RIDE_STATUSES:
        item.update(_location_fields(ride))
    if (
        membership.closed_at is None
        and
        ride.share_phone
        and ride.status in PHONE_VISIBLE_RIDE_STATUSES
        and ride.status not in TERMINAL_RIDE_STATUSES
    ):
        item['passenger_phone_number'] = ride.passenger.phone
    return item


class AssignedPoolListView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL,)

    def get(self, request):
        _validate_collection_query(request)
        mode = access_mode(request.user)
        pools, next_cursor = cursor_page(
            _pool_queryset_for_driver(request.user, mode=mode),
            request,
            timestamp_field='created_at',
        )
        return success(
            [_pool_list_item(pool) for pool in pools],
            meta={'next_cursor': next_cursor},
        )


class DriverPoolHistoryView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL,)

    def get(self, request):
        _validate_collection_query(request)
        pools, next_cursor = cursor_page(
            Pool.objects.filter(
                driver_id=request.user.pk,
                status__in=[Pool.Status.UNASSIGNED, Pool.Status.CANCELLED, Pool.Status.COMPLETED],
            ),
            request,
            timestamp_field='created_at',
        )
        return success(
            [_pool_list_item(pool) for pool in pools],
            meta={'next_cursor': next_cursor},
        )


class PoolDetailView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER, UserAccount.Role.PASSENGER)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def get(self, request, pool_id):
        _validate_detail_query(request)
        pool = Pool.objects.filter(pk=pool_id).first()
        if pool is None or not _pool_authorized(request.user, pool, mode=access_mode(request.user)):
            raise NotFound()
        return success(_pool_detail_projection(request.user, pool))


class PoolMemberListView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER, UserAccount.Role.PASSENGER)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def get(self, request, pool_id):
        _validate_collection_query(request)
        pool = Pool.objects.filter(pk=pool_id).first()
        mode = access_mode(request.user)
        if pool is None or not _pool_authorized(request.user, pool, mode=mode):
            raise NotFound()

        memberships = PoolMembership.objects.filter(pool_id=pool.pk, closed_at__isnull=True)
        memberships = memberships.select_related('ride_request__passenger').order_by('joined_at', 'pk')
        if mode == TRIP_RESOLUTION:
            if pool.status not in {Pool.Status.STARTED, Pool.Status.INTERRUPTED}:
                raise NotFound()
            memberships = memberships.filter(
                Q(ride_request__passenger_id=request.user.pk)
                | Q(ride_request__status__in=[RideRequest.Status.STARTED, RideRequest.Status.INTERRUPTED])
            )
        rows, next_cursor = cursor_page(
            memberships,
            request,
            timestamp_field='joined_at',
        )
        return success(
            [_pool_member_item(request.user, pool, member) for member in rows],
            meta={'next_cursor': next_cursor},
        )
