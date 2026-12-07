from datetime import timezone as datetime_timezone
import math

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.views import APIView

from accounts.models import UserAccount
from api.exceptions import ContractError
from api.permissions import ContractAccessPermission, FULL, TRIP_RESOLUTION, access_mode, can_resolve_ride
from api.responses import success
from accounts.services import start_deletion_grace_if_resolved_locked
from .creation import (
    RideCreationUnavailable, RidePointOutsideCorridor, RideRoutingUnavailable,
    RideServiceAreaUnavailable, create_ride_request, estimate_fare_distance,
    estimate_ride_distance,
)
from .matching import fare_poisha
from .phase2 import is_phase2
from .services import accept_pool, cancel_passenger_ride, unassign_driver_pool
from .models import Pool, PoolMembership, RideRequest, RideStatusHistory
from .location_services import completion_location_flag
from vehicles.models import Vehicle


def _utc(value):
    if value is None:
        return None
    return value.astimezone(datetime_timezone.utc).isoformat().replace('+00:00', 'Z')


def _method(value):
    return value in RideRequest._meta.get_field('payment_method').choices


class RideCreateView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER,)
    allowed_modes = (FULL,)

    def post(self, request):
        required = {
            'pickup', 'destination', 'seats', 'vehicle_preference',
            'ac_preference', 'pool_preference', 'payment_method',
        }
        allowed = required | {'share_phone'}
        if not isinstance(request.data, dict) or not required <= set(request.data) or set(request.data) - allowed:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Required ride fields are missing or unsupported fields were supplied.']},
            )
        fields = {}
        points = {}
        for name in ('pickup', 'destination'):
            point = request.data.get(name)
            if not isinstance(point, dict) or set(point) - {'latitude', 'longitude', 'address'} or not {'latitude', 'longitude'} <= set(point):
                fields[name] = ['Must contain latitude, longitude, and optional address only.']
                continue
            for axis, lower, upper in (('latitude', -90, 90), ('longitude', -180, 180)):
                value = point.get(axis)
                try:
                    valid = (
                        not isinstance(value, bool)
                        and isinstance(value, (int, float))
                        and math.isfinite(float(value))
                        and lower <= value <= upper
                    )
                except (OverflowError, TypeError, ValueError):
                    valid = False
                if not valid:
                    fields[f'{name}.{axis}'] = ['Must be numeric and within the coordinate range.']
            address = point.get('address', '')
            if address is not None and (not isinstance(address, str) or len(address) > 255):
                fields[f'{name}.address'] = ['Must be text of at most 255 characters.']
            points[name] = point
        seats = request.data.get('seats')
        if isinstance(seats, bool) or not isinstance(seats, int) or not 1 <= seats <= 3:
            fields['seats'] = ['Must be an integer from 1 through 3.']
        vehicle_preference = request.data.get('vehicle_preference')
        vehicle_values = {'ANY', 'PRIVATE_CAR', 'CNG', 'LEGUNA', 'BIKE', 'RICKSHAW'}
        if not isinstance(vehicle_preference, str) or vehicle_preference not in vehicle_values:
            fields['vehicle_preference'] = ['Choose ANY or a supported vehicle type.']
        ac_preference = request.data.get('ac_preference')
        if vehicle_preference == 'PRIVATE_CAR':
            if not isinstance(ac_preference, str) or ac_preference not in {'ANY', 'AC', 'NON_AC'}:
                fields['ac_preference'] = ['Choose ANY, AC, or NON_AC for PRIVATE_CAR.']
        elif ac_preference != 'NOT_APPLICABLE':
            fields['ac_preference'] = ['AC preference must be NOT_APPLICABLE for this vehicle preference.']
        pool_preference = request.data.get('pool_preference')
        if pool_preference != 'ANY':
            fields['pool_preference'] = ['Only the supported ANY option is available.']
        method = request.data.get('payment_method')
        if not isinstance(method, str) or method not in {'CASH', 'BKASH', 'NAGAD'}:
            fields['payment_method'] = ['Choose CASH, BKASH, or NAGAD.']
        share_phone = request.data.get('share_phone', False)
        if not isinstance(share_phone, bool):
            fields['share_phone'] = ['Must be a boolean.']
        if fields:
            raise ContractError('The request contains invalid fields.', code='VALIDATION_ERROR', fields=fields)
        try:
            ride, outcome = create_ride_request(
                passenger_id=request.user.pk,
                pickup={**points['pickup'], 'address': points['pickup'].get('address') or ''},
                destination={**points['destination'], 'address': points['destination'].get('address') or ''},
                seats=seats,
                vehicle_preference=vehicle_preference,
                ac_preference=ac_preference,
                pool_preference=pool_preference,
                payment_method=method,
                share_phone=share_phone,
            )
        except RideCreationUnavailable as exc:
            raise ContractError('Phase 1 zone centers are not configured.', code='SERVICE_UNAVAILABLE', status_code=503) from exc
        except RidePointOutsideCorridor as exc:
            raise ContractError(
                'A selected point is outside the supported service area or the route is invalid.',
                code='VALIDATION_ERROR', fields={'pickup': ['Choose a point inside the configured service area.'], 'destination': ['Choose a point inside the configured service area.']},
            ) from exc
        except RideServiceAreaUnavailable as exc:
            raise ContractError('The Phase 2 service area is not configured.', code='SERVICE_UNAVAILABLE', status_code=503) from exc
        except RideRoutingUnavailable as exc:
            raise ContractError('A road route could not be calculated. Try again shortly.', code='PROVIDER_UNAVAILABLE', status_code=503) from exc
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'FORBIDDEN':
            raise PermissionDenied()
        if outcome == 'CONFLICT':
            raise ContractError('An active ride already exists or the request changed concurrently.', code='CONFLICT', status_code=409)
        return success({'id': str(ride.pk), 'status': ride.status, 'seats': ride.seats}, status=status.HTTP_201_CREATED)


class RideFareEstimateView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER,)
    allowed_modes = (FULL,)

    def post(self, request):
        if not isinstance(request.data, dict) or set(request.data) != {'pickup', 'destination'}:
            raise ContractError(
                'The request must contain pickup and destination coordinates.',
                code='VALIDATION_ERROR',
                fields={'pickup': ['Required.'], 'destination': ['Required.']},
            )
        points = {}
        fields = {}
        for name in ('pickup', 'destination'):
            point = request.data.get(name)
            if not isinstance(point, dict) or set(point) != {'latitude', 'longitude'}:
                fields[name] = ['Must contain latitude and longitude only.']
                continue
            normalized = {}
            for axis, lower, upper in (('latitude', -90, 90), ('longitude', -180, 180)):
                value = point.get(axis)
                try:
                    valid = (
                        not isinstance(value, bool)
                        and isinstance(value, (int, float))
                        and math.isfinite(float(value))
                        and lower <= value <= upper
                    )
                except (OverflowError, TypeError, ValueError):
                    valid = False
                if not valid:
                    fields[f'{name}.{axis}'] = ['Must be numeric and within the coordinate range.']
                else:
                    normalized[axis] = float(value)
            if len(normalized) == 2:
                points[name] = normalized
        if fields:
            raise ContractError('The request contains invalid coordinates.', code='VALIDATION_ERROR', fields=fields)
        try:
            route_data = estimate_fare_distance(
                pickup=points['pickup'], destination=points['destination'],
            )
        except RideRoutingUnavailable as exc:
            raise ContractError('A road route could not be calculated. Try again shortly.', code='PROVIDER_UNAVAILABLE', status_code=503) from exc
        distance_m = route_data['distance_m']
        subtotal_poisha, _, solo_fare_poisha = fare_poisha(distance_m, 1)
        return success({
            'distance_m': distance_m,
            'solo_fare_poisha': solo_fare_poisha,
            'subtotal_poisha': subtotal_poisha,
        })


class RideCollectionView(RideCreateView):
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def get(self, request):
        from api.pagination import cursor_page
        from .read_api import _ride_list_item, _ride_queryset, _validate_collection_query

        _validate_collection_query(request)
        rows, next_cursor = cursor_page(
            _ride_queryset(request.user), request, timestamp_field='requested_at',
        )
        return success([_ride_list_item(row) for row in rows], meta={'next_cursor': next_cursor})

    def post(self, request):
        if request.user.role != UserAccount.Role.PASSENGER or access_mode(request.user) != FULL:
            raise PermissionDenied()
        return super().post(request)


class RideCancelView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def post(self, request, ride_id):
        if set(request.data) - {'reason'}:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Only optional reason is accepted.']},
            )
        reason = request.data.get('reason')
        if 'reason' in request.data and (
            not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 255
        ):
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'reason': ['Must be non-empty text of at most 255 characters when supplied.']},
            )
        ride, outcome = cancel_passenger_ride(ride_id, request.user.pk, reason=reason)
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'FORBIDDEN':
            raise PermissionDenied()
        if outcome == 'CONFLICT':
            raise ContractError('The ride cannot be cancelled in its current state.', code='CONFLICT', status_code=409)
        return success({'ride_id': str(ride.pk), 'status': ride.status, 'amount_due_poisha': 0})


class RidePaymentMethodView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def patch(self, request, ride_id):
        if set(request.data) != {'payment_method'}:
            raise ContractError(
                'The request contains invalid fields.',
                code='VALIDATION_ERROR',
                fields={'payment_method': ['Required; other fields are not accepted.']},
            )
        method = request.data.get('payment_method')
        if method not in {'CASH', 'BKASH', 'NAGAD'}:
            raise ContractError(
                'The request contains invalid fields.',
                code='VALIDATION_ERROR',
                fields={'payment_method': ['Choose CASH, BKASH, or NAGAD.']},
            )
        try:
            with transaction.atomic():
                ride = RideRequest.objects.select_for_update().get(
                    pk=ride_id,
                    passenger_id=request.user.pk,
                )
                if ride.status == RideRequest.Status.CANCELLED:
                    raise ContractError('Payment method cannot be changed for a cancelled ride.', code='CONFLICT', status_code=409)
                membership = PoolMembership.objects.filter(ride_request_id=ride.pk).order_by('-joined_at', '-id').first()
                if membership and membership.payment_status == 'PAID':
                    raise ContractError('Payment is already marked paid.', code='CONFLICT', status_code=409)
                if access_mode(request.user) == TRIP_RESOLUTION and not can_resolve_ride(request.user, ride):
                    raise NotFound()
                ride.payment_method = method
                ride.payment_method_updated_at = timezone.now()
                ride.save(update_fields=['payment_method', 'payment_method_updated_at'])
        except RideRequest.DoesNotExist as exc:
            raise NotFound() from exc
        return success({
            'ride_id': str(ride.pk),
            'payment_method': ride.payment_method,
            'payment_status': membership.payment_status if membership else 'UNPAID',
        })


class PoolAcceptView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL,)

    def post(self, request, pool_id):
        if request.data:
            raise ContractError(
                'This command does not accept a request body.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Request body must be empty.']},
            )
        pool, result = accept_pool(pool_id, request.user.pk)
        if result == 'NOT_FOUND':
            raise NotFound()
        if result == 'FORBIDDEN':
            raise PermissionDenied()
        if result == 'CONFLICT':
            raise ContractError(
                'The pool cannot be accepted in its current state.',
                code='CONFLICT',
                status_code=409,
            )
        return success({'id': str(pool.pk), 'status': pool.status})


class PoolUnassignView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL,)
    reject_only = False

    def post(self, request, pool_id):
        if set(request.data) != {'reason'}:
            raise ContractError(
                'The request must contain exactly one reason.',
                code='VALIDATION_ERROR',
                fields={'reason': ['Required; other fields are not accepted.']},
            )
        reason = request.data.get('reason')
        if not isinstance(reason, str) or not reason.strip():
            raise ContractError(
                'The request contains invalid fields.',
                code='VALIDATION_ERROR',
                fields={'reason': ['Must be a non-empty string.']},
            )
        pool, outcome = unassign_driver_pool(
            pool_id, request.user.pk, reason=reason.strip(), reject=self.reject_only,
        )
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'FORBIDDEN':
            raise PermissionDenied('This action is not permitted.')
        if outcome == 'CONFLICT':
            raise ContractError('The pool cannot be unassigned in its current state.', code='CONFLICT', status_code=409)
        return success({'id': str(pool.pk), 'status': pool.status})


class PoolRejectView(PoolUnassignView):
    reject_only = True


def _lock_assigned_ride(ride_id, driver_id, *, lock_participants=False):
    membership_ref = PoolMembership.objects.filter(
        ride_request_id=ride_id,
        closed_at__isnull=True,
    ).values('pool_id').first()
    if not membership_ref:
        raise NotFound()
    pool_ref = Pool.objects.filter(pk=membership_ref['pool_id']).values('vehicle_id', 'driver_id').first()
    if pool_ref is None or pool_ref['driver_id'] != driver_id:
        raise NotFound()
    locked_users = {}
    if lock_participants:
        ride_ref = RideRequest.objects.filter(pk=ride_id).values('passenger_id').first()
        if ride_ref is None:
            raise NotFound()
        vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(
            pk=pool_ref['vehicle_id'],
        ).first()
        if vehicle is None:
            raise NotFound()
        user_ids = sorted({driver_id, ride_ref['passenger_id']})
        locked_users = {
            user.pk: user for user in UserAccount.objects.filter(pk__in=user_ids).order_by('pk')
            .select_for_update(no_key=True, of=('self',))
        }
        if set(locked_users) != set(user_ids):
            raise NotFound()
    pool = Pool.objects.select_for_update(no_key=True, of=('self',)).filter(
        pk=membership_ref['pool_id'],
    ).first()
    if (
        pool is None
        or pool.driver_id != driver_id
        or pool.vehicle_id != pool_ref['vehicle_id']
    ):
        raise NotFound()
    rides = list(
        RideRequest.objects.select_for_update(no_key=True, of=('self',))
        .filter(poolmembership__pool_id=pool.pk, poolmembership__closed_at__isnull=True)
        .order_by('pk')
    )
    ride = next((row for row in rides if row.pk == ride_id), None)
    if ride is None:
        raise NotFound()
    membership = PoolMembership.objects.select_for_update().filter(
        ride_request_id=ride.pk,
        pool_id=pool.pk,
        closed_at__isnull=True,
    ).first()
    if membership is None:
        raise NotFound()
    return pool, rides, ride, membership, locked_users


def _project_pool_status(
    pool, rides, *, closed_by_type=None, closed_by_user_id=None, closed_reason=None,
):
    live = [ride.status for ride in rides if ride.status not in {RideRequest.Status.COMPLETED, RideRequest.Status.CANCELLED}]
    if not live:
        if PoolMembership.objects.filter(pool_id=pool.pk, closed_at__isnull=True).exists():
            # Ride status alone cannot close a pool: membership is the source
            # of truth for seat ownership and must be released exactly once.
            pool.updated_at = timezone.now()
            pool.save(update_fields=['updated_at'])
            return
        has_completed = any(ride.status == RideRequest.Status.COMPLETED for ride in rides)
        pool.status = Pool.Status.COMPLETED if has_completed else Pool.Status.CANCELLED
        pool.closed_at = timezone.now()
        pool.seats_taken = 0
        if pool.status == Pool.Status.COMPLETED:
            pool.closed_by_type = None
            pool.closed_by_user_id = None
            pool.closed_reason = None
        else:
            pool.closed_by_type = closed_by_type or Pool.CloserType.SYSTEM
            pool.closed_by_user_id = closed_by_user_id
            pool.closed_reason = closed_reason
    elif Pool.Status.INTERRUPTED in live:
        pool.status = Pool.Status.INTERRUPTED
    elif Pool.Status.STARTED in live:
        pool.status = Pool.Status.STARTED
    elif Pool.Status.DRIVER_ARRIVED in live:
        pool.status = Pool.Status.DRIVER_ARRIVED
    elif Pool.Status.ACCEPTED in live:
        pool.status = Pool.Status.ACCEPTED
    else:
        pool.status = Pool.Status.OPEN
    pool.updated_at = timezone.now()
    fields = ['status', 'updated_at']
    if pool.closed_at is not None:
        fields += ['closed_at', 'seats_taken', 'closed_by_type', 'closed_by_user_id', 'closed_reason']
    pool.save(update_fields=fields)


class RideLifecycleView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)
    target_status = None

    def post(self, request, ride_id):
        if request.data:
            raise ContractError(
                'This command does not accept a request body.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Request body must be empty.']},
            )
        try:
            with transaction.atomic():
                pool, rides, ride, membership, locked_users = _lock_assigned_ride(
                    ride_id,
                    request.user.pk,
                    lock_participants=self.target_status == RideRequest.Status.COMPLETED,
                )
                target = self.target_status
                allowed_modes = set(self.allowed_modes)
                if target in {RideRequest.Status.DRIVER_ARRIVED, RideRequest.Status.STARTED}:
                    allowed_modes = {FULL}
                elif target == RideRequest.Status.COMPLETED and request.user.status != UserAccount.Status.ACTIVE:
                    if not can_resolve_ride(request.user, ride):
                        raise NotFound()
                if ride.status == target:
                    if target == RideRequest.Status.COMPLETED:
                        now = timezone.now()
                        for user in locked_users.values():
                            start_deletion_grace_if_resolved_locked(user, now=now)
                    return_data = {'id': str(ride.pk), 'status': ride.status}
                    if target == RideRequest.Status.COMPLETED:
                        return_data['completion_flag_code'] = ride.completion_flag_code
                    return success(return_data)
                transitions = {
                    RideRequest.Status.DRIVER_ARRIVED: {RideRequest.Status.ACCEPTED},
                    RideRequest.Status.STARTED: {RideRequest.Status.DRIVER_ARRIVED},
                    RideRequest.Status.COMPLETED: {RideRequest.Status.STARTED},
                }
                if ride.status not in transitions[target]:
                    raise ContractError('The ride cannot make this transition from its current state.', code='CONFLICT', status_code=409)
                previous = ride.status
                ride.status = target
                fields = ['status', 'updated_at']
                if target == RideRequest.Status.COMPLETED:
                    ride.ended_at = timezone.now()
                    ride.completion_flag_code = completion_location_flag(ride)
                    ride.completion_flagged_at = timezone.now() if ride.completion_flag_code else None
                    fields += ['ended_at', 'completion_flagged_at', 'completion_flag_code']
                ride.updated_at = timezone.now()
                ride.save(update_fields=fields)
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk,
                    pool_id=pool.pk,
                    from_status=previous,
                    to_status=target,
                    actor_type=RideStatusHistory.ActorType.DRIVER,
                    changed_by_id=request.user.pk,
                )
                if target == RideRequest.Status.COMPLETED:
                    membership.closed_at = timezone.now()
                    membership.close_reason = PoolMembership.CloseReason.COMPLETED
                    membership.save(update_fields=['closed_at', 'close_reason'])
                    pool.seats_taken = max(0, pool.seats_taken - membership.seats)
                _project_pool_status(pool, rides)
                if target == RideRequest.Status.COMPLETED:
                    now = timezone.now()
                    for user in locked_users.values():
                        start_deletion_grace_if_resolved_locked(user, now=now)
        except (RideRequest.DoesNotExist, Pool.DoesNotExist, PoolMembership.DoesNotExist) as exc:
            raise NotFound() from exc
        data = {'id': str(ride.pk), 'status': ride.status}
        if target == RideRequest.Status.COMPLETED:
            data['completion_flag_code'] = ride.completion_flag_code
        return success(data, status=status.HTTP_200_OK)


class RideArriveView(RideLifecycleView):
    target_status = RideRequest.Status.DRIVER_ARRIVED
    allowed_modes = (FULL,)


class RideStartView(RideLifecycleView):
    target_status = RideRequest.Status.STARTED
    allowed_modes = (FULL,)


class RideCompleteView(RideLifecycleView):
    target_status = RideRequest.Status.COMPLETED


class RideMarkPaidView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def post(self, request, ride_id):
        if request.data:
            raise ContractError(
                'This command does not accept a request body.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Request body must be empty.']},
            )
        try:
            with transaction.atomic():
                membership_ref = PoolMembership.objects.filter(
                    ride_request_id=ride_id,
                ).order_by('-joined_at', '-pk').values(
                    'pk', 'pool_id', 'pool__vehicle_id', 'pool__driver_id',
                ).first()
                if membership_ref is None or membership_ref['pool__driver_id'] != request.user.pk:
                    raise NotFound()

                vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=membership_ref['pool__vehicle_id'],
                ).first()
                if vehicle is None:
                    raise NotFound()
                driver = UserAccount.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=request.user.pk,
                ).first()
                if driver is None or driver.role != UserAccount.Role.DRIVER:
                    raise NotFound()
                pool = Pool.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=membership_ref['pool_id'],
                    vehicle_id=vehicle.pk,
                    driver_id=driver.pk,
                ).first()
                if pool is None:
                    raise NotFound()
                ride = RideRequest.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=ride_id,
                ).first()
                membership = PoolMembership.objects.select_for_update().filter(
                    pk=membership_ref['pk'],
                    pool_id=pool.pk,
                    ride_request_id=ride_id,
                ).first()
                if ride is None or membership is None:
                    raise NotFound()
                if ride.status != RideRequest.Status.COMPLETED:
                    raise ContractError('Only a completed ride can be marked paid.', code='CONFLICT', status_code=409)
                if (
                    access_mode(driver) == TRIP_RESOLUTION
                    and pool.status not in {Pool.Status.STARTED, Pool.Status.INTERRUPTED}
                ):
                    raise NotFound()
                if membership.payment_status == 'PAID':
                    if membership.paid_by_driver_id == driver.pk:
                        return success({
                            'ride_id': str(ride.pk),
                            'payment_status': 'PAID',
                            'paid_at': _utc(membership.paid_at),
                        })
                    raise NotFound()
                membership.payment_status = 'PAID'
                membership.paid_at = timezone.now()
                membership.paid_by_driver_id = driver.pk
                membership.save(update_fields=['payment_status', 'paid_at', 'paid_by_driver_id'])
        except PoolMembership.DoesNotExist as exc:
            raise NotFound() from exc
        return success({
            'ride_id': str(ride.pk),
            'payment_status': membership.payment_status,
            'paid_at': _utc(membership.paid_at),
        })


class RideFareView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def get(self, request, ride_id):
        ride = RideRequest.objects.filter(pk=ride_id).first()
        if ride is None:
            raise NotFound()
        membership = PoolMembership.objects.filter(ride_request_id=ride.pk).order_by('-joined_at', '-id').first()
        if membership is None:
            raise NotFound()
        restricted = access_mode(request.user) == TRIP_RESOLUTION
        if request.user.role == UserAccount.Role.PASSENGER:
            if ride.passenger_id != request.user.pk or (restricted and not can_resolve_ride(request.user, ride)):
                raise NotFound()
            return success({
                'subtotal_poisha': membership.subtotal_poisha,
                'discount_poisha': membership.discount_poisha,
                'final_poisha': 0 if ride.status == RideRequest.Status.CANCELLED else membership.final_poisha,
                'payment_status': membership.payment_status,
            })
        if membership.pool.driver_id != request.user.pk:
            raise NotFound()
        if restricted and not (
            can_resolve_ride(request.user, ride)
            or (
                ride.status == RideRequest.Status.COMPLETED
                and membership.pool.status in {Pool.Status.STARTED, Pool.Status.INTERRUPTED}
            )
        ):
            raise NotFound()
        return success({
            'final_poisha': 0 if ride.status == RideRequest.Status.CANCELLED else membership.final_poisha,
            'payment_status': membership.payment_status,
        })


class DriverIncomeSummaryView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL,)

    def get(self, request):
        totals = PoolMembership.objects.filter(
            pool__driver_id=request.user.pk,
        ).values('ride_request__payment_method', 'payment_status').annotate(
            total=Sum('final_poisha'),
        )
        collected = {'CASH': 0, 'BKASH': 0, 'NAGAD': 0}
        pending = {'CASH': 0, 'BKASH': 0, 'NAGAD': 0}
        for row in totals:
            method = row['ride_request__payment_method']
            if method not in collected:
                continue
            target = collected if row['payment_status'] == 'PAID' else pending
            target[method] += row['total'] or 0
        return success({
            'collected_poisha': collected,
            'pending_poisha': pending,
        })
