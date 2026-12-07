from datetime import timedelta, timezone as datetime_timezone

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.permissions import BasePermission
from rest_framework.views import APIView

from accounts.models import UserAccount
from accounts.services import start_deletion_grace_if_resolved_locked
from api.permissions import (
    ContractAccessPermission,
    FULL,
    TRIP_RESOLUTION,
    access_mode,
    qualifying_ride_queryset,
)
from api.responses import success
from notifications.models import Notification
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from rides.location_services import completion_location_flag
from rides.api import _project_pool_status
from vehicles.models import Vehicle
from api.exceptions import ContractError
from api.pagination import cursor_page
from .models import (
    DriverComplaint,
    EmergencyCompletionProposal,
    EmergencyCompletionProposalAction,
    EmergencyReport,
    EmergencyReportRide,
)


class EmergencyDetailPermission(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.role == UserAccount.Role.ADMIN:
            return user.status == UserAccount.Status.ACTIVE and user.suspended_at is None
        return (
            user.role in (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
            and access_mode(user) in (FULL, TRIP_RESOLUTION)
        )


def _locked_pool_rides(pool_id, *, active_only=False):
    memberships = PoolMembership.objects.filter(pool_id=pool_id)
    if active_only:
        memberships = memberships.filter(closed_at__isnull=True)
    return list(RideRequest.objects.select_for_update(
        no_key=True, of=('self',),
    ).filter(
        pk__in=memberships.values('ride_request_id'),
    ).order_by('pk'))


class EmergencyDetailView(APIView):
    """Return an emergency report only to its authorized participants."""

    permission_classes = [EmergencyDetailPermission]

    def get(self, request, report_id):
        report = EmergencyReport.objects.select_related('resolved_by').filter(pk=report_id).first()
        if report is None:
            raise NotFound()

        user = request.user
        if user.role == UserAccount.Role.ADMIN:
            linked_ride_ids = EmergencyReportRide.objects.filter(
                emergency_report_id=report.pk,
            ).values_list('ride_request_id', flat=True)
            related_rides = RideRequest.objects.filter(
                pk__in=linked_ride_ids,
            ).select_related('passenger').order_by('pk')
            return success({
                'id': str(report.pk),
                'category': report.category,
                'status': 'RESOLVED' if report.resolved_at is not None else 'OPEN',
                'description': report.description,
                'created_at': _timestamp(report.created_at),
                'resolved_at': _timestamp(report.resolved_at),
                'resolved_by': ({
                    'id': str(report.resolved_by_id),
                    'full_name': report.resolved_by.full_name,
                } if report.resolved_by_id else None),
                'related_rides': [{
                    'ride_id': str(ride.pk),
                    'status': ride.status,
                    'passenger_id': str(ride.passenger_id),
                    'passenger_name': ride.passenger.full_name,
                } for ride in related_rides],
            })
        passenger_view = False
        restricted = access_mode(user) == TRIP_RESOLUTION
        if user.role == UserAccount.Role.PASSENGER:
            linked_ride_ids = EmergencyReportRide.objects.filter(
                emergency_report_id=report.pk,
            ).values_list('ride_request_id', flat=True)
            rides = RideRequest.objects.filter(
                pk__in=linked_ride_ids,
                passenger_id=user.pk,
            )
            if restricted:
                rides = rides.filter(pk__in=qualifying_ride_queryset(user).values('pk'))
            passenger_view = rides.exists()
            authorized = passenger_view
        else:
            pool = Pool.objects.filter(pk=report.pool_id, driver_id=user.pk)
            if restricted:
                pool = pool.filter(status__in=(Pool.Status.STARTED, Pool.Status.INTERRUPTED))
                authorized = pool.exists()
            else:
                authorized = pool.exists() or report.reported_by_id == user.pk

        if not authorized:
            raise NotFound()

        data = {
            'id': str(report.pk),
            'category': report.category,
            'status': 'RESOLVED' if report.resolved_at is not None else 'OPEN',
        }
        if user.role == UserAccount.Role.DRIVER:
            data['description'] = report.description
        return success(data)


class DriverEmergencyReportListView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def get(self, request):
        if set(request.query_params) - {'cursor', 'limit'} or any(
            len(request.query_params.getlist(key)) != 1 for key in request.query_params
        ):
            raise ContractError(
                'The request contains unsupported query parameters.',
                code='VALIDATION_ERROR',
                fields={'query_params': ['Only cursor and limit are accepted.']},
            )
        mode = access_mode(request.user)
        driver_pools = Pool.objects.filter(driver_id=request.user.pk)
        if mode == TRIP_RESOLUTION:
            driver_pools = driver_pools.filter(status__in=(Pool.Status.STARTED, Pool.Status.INTERRUPTED))
        reports = EmergencyReport.objects.filter(
            Q(pool_id__in=driver_pools.values('pk'))
            | (Q(reported_by_id=request.user.pk) if mode == FULL else Q(pk__in=[]))
        )
        rows, next_cursor = cursor_page(reports, request, timestamp_field='created_at')
        return success([{
            'id': str(row.pk),
            'category': row.category,
            'status': 'RESOLVED' if row.resolved_at is not None else 'OPEN',
            'created_at': _timestamp(row.created_at),
        } for row in rows], meta={'next_cursor': next_cursor})


def _ride_id_from_request(request):
    if set(request.data) != {'ride_id'}:
        raise ContractError(
            'The request contains invalid fields.',
            code='VALIDATION_ERROR',
            fields={'ride_id': ['Required.']},
        )
    value = request.data.get('ride_id')
    if not isinstance(value, str):
        raise ContractError(
            'The request contains invalid fields.',
            code='VALIDATION_ERROR',
            fields={'ride_id': ['Must be a positive decimal-string ID.']},
        )
    try:
        ride_id = int(value)
    except (TypeError, ValueError) as exc:
        raise ContractError(
            'The request contains invalid fields.',
            code='VALIDATION_ERROR',
            fields={'ride_id': ['Must be a positive decimal-string ID.']},
        ) from exc
    if ride_id < 1 or str(ride_id) != str(value):
        raise ContractError(
            'The request contains invalid fields.',
            code='VALIDATION_ERROR',
            fields={'ride_id': ['Must be a positive decimal-string ID.']},
        )
    return ride_id


class EmergencyCreateView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def post(self, request):
        if set(request.data) - {'ride_id', 'category', 'description'} or not {'ride_id', 'category'} <= set(request.data):
            raise ContractError(
                'The request contains invalid fields.',
                code='VALIDATION_ERROR',
                fields={'ride_id': ['Required.'], 'category': ['Required.'], 'non_field_errors': ['Unsupported fields are not accepted.']},
            )
        raw_ride_id = request.data.get('ride_id')
        try:
            if not isinstance(raw_ride_id, str):
                raise ValueError
            ride_id = int(raw_ride_id)
            if str(ride_id) != raw_ride_id or ride_id < 1:
                raise ValueError
        except (TypeError, ValueError):
            raise ContractError('The request contains invalid fields.', code='VALIDATION_ERROR', fields={'ride_id': ['Must be a positive decimal-string ID.']})
        category = request.data.get('category')
        if category not in EmergencyReport.Category.values:
            raise ContractError('The request contains invalid fields.', code='VALIDATION_ERROR', fields={'category': ['Choose a supported emergency category.']})
        description = request.data.get('description')
        if description is not None and not isinstance(description, str):
            raise ContractError('The request contains invalid fields.', code='VALIDATION_ERROR', fields={'description': ['Must be a string when supplied.']})

        membership_ref = PoolMembership.objects.filter(ride_request_id=ride_id, closed_at__isnull=True).values('pool_id').first()
        if membership_ref is None:
            raise NotFound()
        pool_ref = Pool.objects.filter(pk=membership_ref['pool_id']).values('vehicle_id', 'driver_id').first()
        if pool_ref is None or pool_ref['driver_id'] != request.user.pk:
            raise NotFound()
        try:
            with transaction.atomic():
                vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(pk=pool_ref['vehicle_id']).first()
                if vehicle is None:
                    raise NotFound()
                member_refs = list(PoolMembership.objects.filter(
                    pool_id=membership_ref['pool_id'],
                    closed_at__isnull=True,
                ).values_list('ride_request_id', 'ride_request__passenger_id'))
                user_ids = sorted({pool_ref['driver_id'], *(passenger_id for _, passenger_id in member_refs)})
                users = {
                    user.pk: user for user in UserAccount.objects.filter(pk__in=user_ids)
                    .order_by('pk').select_for_update(no_key=True, of=('self',))
                }
                if set(users) != set(user_ids):
                    raise NotFound()
                driver = users[request.user.pk]
                if driver.role != UserAccount.Role.DRIVER or access_mode(driver) not in (FULL, TRIP_RESOLUTION):
                    raise NotFound()
                pool = Pool.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=membership_ref['pool_id'],
                    driver_id=driver.pk,
                    vehicle_id=vehicle.pk,
                ).first()
                if pool is None:
                    raise NotFound()
                rides = _locked_pool_rides(pool.pk, active_only=True)
                memberships = list(PoolMembership.objects.select_for_update().filter(
                    pool_id=pool.pk,
                    closed_at__isnull=True,
                ).order_by('ride_request_id'))
                rides_by_id = {ride.pk: ride for ride in rides}
                if pool.status != Pool.Status.STARTED or ride_id not in rides_by_id:
                    raise ContractError('An emergency can be reported only for an assigned STARTED trip.', code='CONFLICT', status_code=409)
                if not memberships or any(rides_by_id[m.ride_request_id].status != RideRequest.Status.STARTED for m in memberships):
                    raise ContractError('The pool does not have a consistent STARTED trip state.', code='CONFLICT', status_code=409)
                now = timezone.now()
                report = EmergencyReport.objects.create(
                    pool_id=pool.pk,
                    reported_by_id=driver.pk,
                    category=category,
                    description=description,
                )
                for membership in memberships:
                    ride = rides_by_id[membership.ride_request_id]
                    ride.status = RideRequest.Status.INTERRUPTED
                    ride.interrupted_at = now
                    ride.updated_at = now
                    ride.save(update_fields=['status', 'interrupted_at', 'updated_at'])
                    RideStatusHistory.objects.create(
                        ride_request_id=ride.pk,
                        pool_id=pool.pk,
                        from_status=RideRequest.Status.STARTED,
                        to_status=RideRequest.Status.INTERRUPTED,
                        actor_type=RideStatusHistory.ActorType.DRIVER,
                        changed_by_id=driver.pk,
                        reason=category,
                    )
                    EmergencyReportRide.objects.create(
                        emergency_report_id=report.pk,
                        pool_id=pool.pk,
                        ride_request_id=ride.pk,
                    )
                    Notification.objects.create(
                        recipient_id=ride.passenger_id,
                        type=Notification.Type.TRIP_INTERRUPTED,
                        pool_id=pool.pk,
                        ride_request_id=ride.pk,
                    )
                pool.status = Pool.Status.INTERRUPTED
                pool.updated_at = now
                pool.save(update_fields=['status', 'updated_at'])
        except (Pool.DoesNotExist, RideRequest.DoesNotExist, PoolMembership.DoesNotExist) as exc:
            raise NotFound() from exc
        return success({
            'id': str(report.pk),
            'category': report.category,
            'created_at': _timestamp(report.created_at),
        }, status=status.HTTP_201_CREATED)


def _lock_emergency_ride(*, report_id, ride_id, driver_id):
    membership_ref = PoolMembership.objects.filter(
        ride_request_id=ride_id,
        closed_at__isnull=True,
    ).values('pool_id').first()
    if membership_ref is None:
        raise NotFound()
    pool_ref = Pool.objects.filter(pk=membership_ref['pool_id']).values('vehicle_id', 'driver_id').first()
    ride_ref = RideRequest.objects.filter(pk=ride_id).values('passenger_id').first()
    if pool_ref is None or ride_ref is None or pool_ref['driver_id'] != driver_id:
        raise NotFound()

    vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(
        pk=pool_ref['vehicle_id'],
    ).first()
    if vehicle is None:
        raise NotFound()
    user_ids = sorted({driver_id, ride_ref['passenger_id']})
    locked_users = list(UserAccount.objects.filter(pk__in=user_ids).order_by('pk').select_for_update(no_key=True, of=('self',)))
    if len(locked_users) != len(user_ids):
        raise NotFound()
    pool = Pool.objects.select_for_update(no_key=True, of=('self',)).filter(
        pk=membership_ref['pool_id'],
        driver_id=driver_id,
        vehicle_id=pool_ref['vehicle_id'],
    ).first()
    if pool is None:
        raise NotFound()
    rides = list(RideRequest.objects.select_for_update(no_key=True, of=('self',)).filter(
        poolmembership__pool_id=pool.pk,
        poolmembership__closed_at__isnull=True,
    ).order_by('pk'))
    ride = next((row for row in rides if row.pk == ride_id), None)
    if ride is None:
        raise NotFound()
    membership = PoolMembership.objects.select_for_update().filter(
        pool_id=pool.pk,
        ride_request_id=ride.pk,
        closed_at__isnull=True,
    ).first()
    if membership is None or not EmergencyReportRide.objects.filter(
        emergency_report_id=report_id,
        pool_id=pool.pk,
        ride_request_id=ride.pk,
    ).exists():
        raise NotFound()
    return pool, rides, ride, membership, {user.pk: user for user in locked_users}


class EmergencyRideResumeView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def post(self, request, report_id):
        ride_id = _ride_id_from_request(request)
        try:
            with transaction.atomic():
                report = EmergencyReport.objects.filter(pk=report_id).first()
                if report is None or report.reported_by_id != request.user.pk:
                    raise NotFound()
                pool, rides, ride, membership, users = _lock_emergency_ride(
                    report_id=report.pk,
                    ride_id=ride_id,
                    driver_id=request.user.pk,
                )
                driver = users[request.user.pk]
                if driver.role != UserAccount.Role.DRIVER or access_mode(driver) not in (FULL, TRIP_RESOLUTION):
                    raise NotFound()
                if ride.status == RideRequest.Status.STARTED:
                    return success({'ride_id': str(ride.pk), 'status': ride.status})
                if ride.status != RideRequest.Status.INTERRUPTED:
                    raise ContractError('The ride cannot be resumed from its current state.', code='CONFLICT', status_code=409)
                previous = ride.status
                ride.status = RideRequest.Status.STARTED
                ride.interrupted_at = None
                ride.updated_at = timezone.now()
                ride.save(update_fields=['status', 'interrupted_at', 'updated_at'])
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk,
                    pool_id=pool.pk,
                    from_status=previous,
                    to_status=ride.status,
                    actor_type=RideStatusHistory.ActorType.DRIVER,
                    changed_by_id=driver.pk,
                )
                _project_pool_status(pool, rides)
        except (Pool.DoesNotExist, RideRequest.DoesNotExist, PoolMembership.DoesNotExist) as exc:
            raise NotFound() from exc
        return success({'ride_id': str(ride.pk), 'status': ride.status})


class EmergencyCompletionProposalCreateView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def post(self, request, report_id):
        ride_id = _ride_id_from_request(request)
        try:
            with transaction.atomic():
                report = EmergencyReport.objects.filter(pk=report_id).first()
                if report is None or report.reported_by_id != request.user.pk:
                    raise NotFound()
                pool, rides, ride, membership, users = _lock_emergency_ride(
                    report_id=report.pk,
                    ride_id=ride_id,
                    driver_id=request.user.pk,
                )
                driver = users[request.user.pk]
                if driver.role != UserAccount.Role.DRIVER or access_mode(driver) not in (FULL, TRIP_RESOLUTION):
                    raise NotFound()
                if ride.status != RideRequest.Status.INTERRUPTED:
                    raise ContractError('A completion proposal requires an interrupted ride.', code='CONFLICT', status_code=409)
                proposal = EmergencyCompletionProposal.objects.filter(
                    ride_request_id=ride.pk,
                    status=EmergencyCompletionProposal.Status.PENDING,
                ).first()
                if proposal is not None:
                    return success({'id': str(proposal.pk), 'ride_id': str(ride.pk), 'status': proposal.status})
                proposal = EmergencyCompletionProposal.objects.create(
                    pool_id=pool.pk,
                    ride_request_id=ride.pk,
                    driver_id=driver.pk,
                    status=EmergencyCompletionProposal.Status.PENDING,
                )
                EmergencyCompletionProposalAction.objects.create(
                    proposal_id=proposal.pk,
                    action_sequence=1,
                    action_type=EmergencyCompletionProposalAction.ActionType.PROPOSED,
                    actor_type=EmergencyCompletionProposalAction.ActorType.DRIVER,
                    actor_user_id=driver.pk,
                )
        except IntegrityError as exc:
            raise ContractError('A completion proposal already exists for this ride.', code='CONFLICT', status_code=409) from exc
        except (Pool.DoesNotExist, RideRequest.DoesNotExist, PoolMembership.DoesNotExist) as exc:
            raise NotFound() from exc
        return success({'id': str(proposal.pk), 'ride_id': str(ride.pk), 'status': proposal.status}, status=status.HTTP_201_CREATED)


class EmergencyCompletionProposalConfirmView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def post(self, request, proposal_id):
        if request.data:
            raise ContractError(
                'This command does not accept a request body.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Request body must be empty.']},
            )
        proposal_ref = EmergencyCompletionProposal.objects.filter(pk=proposal_id).values(
            'pool_id', 'ride_request_id', 'driver_id', 'status',
        ).first()
        if proposal_ref is None:
            raise NotFound()
        ride_ref = RideRequest.objects.filter(pk=proposal_ref['ride_request_id']).values('passenger_id').first()
        pool_ref = Pool.objects.filter(pk=proposal_ref['pool_id']).values('vehicle_id').first()
        if ride_ref is None or pool_ref is None or ride_ref['passenger_id'] != request.user.pk:
            raise NotFound()
        try:
            with transaction.atomic():
                vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=pool_ref['vehicle_id'],
                ).first()
                if vehicle is None:
                    raise NotFound()
                user_ids = sorted({request.user.pk, proposal_ref['driver_id']})
                users = {
                    user.pk: user for user in UserAccount.objects.filter(pk__in=user_ids)
                    .order_by('pk').select_for_update(no_key=True, of=('self',))
                }
                if set(users) != set(user_ids):
                    raise NotFound()
                passenger = users[request.user.pk]
                if passenger.role != UserAccount.Role.PASSENGER or access_mode(passenger) not in (FULL, TRIP_RESOLUTION):
                    raise NotFound()
                pool = Pool.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=proposal_ref['pool_id'],
                    vehicle_id=vehicle.pk,
                ).first()
                if pool is None:
                    raise NotFound()
                rides = _locked_pool_rides(pool.pk)
                ride = next((item for item in rides if item.pk == proposal_ref['ride_request_id']), None)
                if ride is None or ride.passenger_id != passenger.pk:
                    raise NotFound()
                membership = PoolMembership.objects.select_for_update().filter(
                    pool_id=pool.pk,
                    ride_request_id=proposal_ref['ride_request_id'],
                ).first()
                proposal = EmergencyCompletionProposal.objects.select_for_update().filter(
                    pk=proposal_id,
                    pool_id=pool.pk,
                    ride_request_id=proposal_ref['ride_request_id'],
                    driver_id=proposal_ref['driver_id'],
                ).first()
                if ride is None or membership is None or proposal is None:
                    raise NotFound()
                if proposal.status == EmergencyCompletionProposal.Status.CONFIRMED:
                    return success({'id': str(proposal.pk), 'status': proposal.status})
                if proposal.status != EmergencyCompletionProposal.Status.PENDING:
                    raise ContractError('The completion proposal is no longer pending.', code='CONFLICT', status_code=409)
                if ride.status != RideRequest.Status.INTERRUPTED or membership.closed_at is not None:
                    raise ContractError('The ride is no longer eligible for completion confirmation.', code='CONFLICT', status_code=409)

                now = timezone.now()
                proposal.status = EmergencyCompletionProposal.Status.CONFIRMED
                proposal.closed_at = now
                proposal.closed_by_type = EmergencyCompletionProposal.ActorType.PASSENGER
                proposal.closed_by_user_id = passenger.pk
                proposal.save(update_fields=['status', 'closed_at', 'closed_by_type', 'closed_by_user_id'])
                EmergencyCompletionProposalAction.objects.create(
                    proposal_id=proposal.pk,
                    action_sequence=2,
                    action_type=EmergencyCompletionProposalAction.ActionType.PASSENGER_CONFIRMED,
                    actor_type=EmergencyCompletionProposalAction.ActorType.PASSENGER,
                    actor_user_id=passenger.pk,
                    created_at=now,
                )
                previous_status = ride.status
                ride.status = RideRequest.Status.COMPLETED
                ride.interrupted_at = None
                ride.ended_at = now
                ride.completion_flag_code = completion_location_flag(ride, now=now)
                ride.completion_flagged_at = now if ride.completion_flag_code else None
                ride.updated_at = now
                ride.save(update_fields=[
                    'status', 'interrupted_at', 'ended_at', 'completion_flagged_at',
                    'completion_flag_code', 'updated_at',
                ])
                membership.closed_at = now
                membership.close_reason = PoolMembership.CloseReason.COMPLETED
                membership.save(update_fields=['closed_at', 'close_reason'])
                pool.seats_taken = max(0, pool.seats_taken - membership.seats)
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk,
                    pool_id=pool.pk,
                    from_status=previous_status,
                    to_status=ride.status,
                    actor_type=RideStatusHistory.ActorType.PASSENGER,
                    changed_by_id=passenger.pk,
                )
                _project_pool_status(pool, rides)
                for user in users.values():
                    start_deletion_grace_if_resolved_locked(user, now=now)
        except (Pool.DoesNotExist, RideRequest.DoesNotExist, PoolMembership.DoesNotExist) as exc:
            raise NotFound() from exc
        return success({'id': str(proposal.pk), 'status': proposal.status})


class EmergencyCompletionProposalWithdrawView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def post(self, request, proposal_id):
        if request.data:
            raise ContractError(
                'This command does not accept a request body.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Request body must be empty.']},
            )
        proposal_ref = EmergencyCompletionProposal.objects.filter(pk=proposal_id).values(
            'pool_id', 'ride_request_id', 'driver_id', 'status', 'closed_by_user_id',
        ).first()
        if proposal_ref is None or proposal_ref['driver_id'] != request.user.pk:
            raise NotFound()
        pool_ref = Pool.objects.filter(pk=proposal_ref['pool_id']).values('vehicle_id', 'driver_id').first()
        ride_ref = RideRequest.objects.filter(pk=proposal_ref['ride_request_id']).values('passenger_id').first()
        if pool_ref is None or ride_ref is None or pool_ref['driver_id'] != request.user.pk:
            raise NotFound()
        try:
            with transaction.atomic():
                vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=pool_ref['vehicle_id'],
                ).first()
                if vehicle is None:
                    raise NotFound()
                user_ids = sorted({request.user.pk, ride_ref['passenger_id']})
                users = {
                    user.pk: user for user in UserAccount.objects.filter(pk__in=user_ids)
                    .order_by('pk').select_for_update(no_key=True, of=('self',))
                }
                if set(users) != set(user_ids):
                    raise NotFound()
                driver = users[request.user.pk]
                if driver.role != UserAccount.Role.DRIVER or access_mode(driver) not in (FULL, TRIP_RESOLUTION):
                    raise NotFound()
                pool = Pool.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=proposal_ref['pool_id'], vehicle_id=vehicle.pk, driver_id=driver.pk,
                ).first()
                if pool is None:
                    raise NotFound()
                rides = _locked_pool_rides(pool.pk)
                ride = next((row for row in rides if row.pk == proposal_ref['ride_request_id']), None)
                if ride is None:
                    raise NotFound()
                membership = PoolMembership.objects.select_for_update().filter(
                    pool_id=pool.pk, ride_request_id=ride.pk,
                ).first()
                proposal = EmergencyCompletionProposal.objects.select_for_update().filter(
                    pk=proposal_id, pool_id=pool.pk,
                    ride_request_id=ride.pk, driver_id=driver.pk,
                ).first()
                if membership is None or proposal is None:
                    raise NotFound()
                if proposal.status == EmergencyCompletionProposal.Status.WITHDRAWN:
                    if proposal.closed_by_type == EmergencyCompletionProposal.ActorType.DRIVER and proposal.closed_by_user_id == driver.pk:
                        return success({'id': str(proposal.pk), 'status': proposal.status})
                    raise ContractError('The proposal is no longer pending.', code='CONFLICT', status_code=409)
                if (
                    proposal.status != EmergencyCompletionProposal.Status.PENDING
                    or ride.status != RideRequest.Status.INTERRUPTED
                    or membership.closed_at is not None
                ):
                    raise ContractError('The proposal is no longer eligible for withdrawal.', code='CONFLICT', status_code=409)

                now = timezone.now()
                proposal.status = EmergencyCompletionProposal.Status.WITHDRAWN
                proposal.closed_at = now
                proposal.closed_by_type = EmergencyCompletionProposal.ActorType.DRIVER
                proposal.closed_by_user_id = driver.pk
                proposal.save(update_fields=['status', 'closed_at', 'closed_by_type', 'closed_by_user'])
                EmergencyCompletionProposalAction.objects.create(
                    proposal_id=proposal.pk,
                    action_sequence=2,
                    action_type=EmergencyCompletionProposalAction.ActionType.DRIVER_WITHDREW,
                    actor_type=EmergencyCompletionProposalAction.ActorType.DRIVER,
                    actor_user_id=driver.pk,
                    created_at=now,
                )
        except IntegrityError as exc:
            raise ContractError('The proposal changed concurrently.', code='CONFLICT', status_code=409) from exc
        return success({'id': str(proposal.pk), 'status': proposal.status})


class PassengerComplaintListView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER,)
    allowed_modes = (FULL,)

    def get(self, request):
        if set(request.query_params) - {'cursor', 'limit'}:
            raise ContractError(
                'The request contains invalid filters.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Unsupported query parameters.']},
            )
        rows, next_cursor = cursor_page(
            DriverComplaint.objects.filter(complainant_id=request.user.pk),
            request,
        )
        return success([{
            'id': str(row.pk),
            'ride_id': str(row.ride_request_id),
            'category': row.category,
            'status': row.status,
            'created_at': _timestamp(row.created_at),
        } for row in rows], meta={'next_cursor': next_cursor})


class PassengerComplaintCreateView(APIView):
    """File against a selected historical pool; derive the Driver from that pool."""
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER,)
    allowed_modes = (FULL,)

    def post(self, request):
        if not isinstance(request.data, dict) or set(request.data) - {
            'ride_id', 'pool_id', 'category', 'description',
        } or not {'ride_id', 'pool_id', 'category'} <= set(request.data):
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Required: ride_id, pool_id, category; optional: description.']},
            )
        ride_id = _positive_id(request.data.get('ride_id'), 'ride_id')
        pool_id = _positive_id(request.data.get('pool_id'), 'pool_id')
        category = request.data.get('category')
        description = request.data.get('description')
        if category not in DriverComplaint.Category.values:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'category': ['Choose a source-defined complaint category.']},
            )
        if description is not None and not isinstance(description, str):
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'description': ['Must be text when supplied.']},
            )

        refs = Pool.objects.filter(pk=pool_id).values('driver_id', 'vehicle_id').first()
        ride_ref = RideRequest.objects.filter(pk=ride_id).values('passenger_id').first()
        if refs is None or ride_ref is None:
            raise NotFound()
        try:
            with transaction.atomic():
                vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=refs['vehicle_id'],
                ).first()
                if vehicle is None:
                    raise NotFound()
                user_ids = sorted({request.user.pk, refs['driver_id']})
                users = {
                    user.pk: user for user in UserAccount.objects.filter(pk__in=user_ids)
                    .order_by('pk').select_for_update(no_key=True, of=('self',))
                }
                if set(users) != set(user_ids):
                    raise NotFound()
                passenger = users[request.user.pk]
                if passenger.role != UserAccount.Role.PASSENGER or ride_ref['passenger_id'] != passenger.pk:
                    raise NotFound()
                pool = Pool.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=pool_id, vehicle_id=vehicle.pk, driver_id=refs['driver_id'],
                ).first()
                if pool is None:
                    raise NotFound()
                rides = _locked_pool_rides(pool.pk)
                ride = next((row for row in rides if row.pk == ride_id), None)
                if ride is None or ride.passenger_id != passenger.pk:
                    raise NotFound()
                membership = PoolMembership.objects.select_for_update().filter(
                    pool_id=pool.pk, ride_request_id=ride.pk,
                ).first()
                if membership is None:
                    raise NotFound()
                eligible_statuses = {
                    RideRequest.Status.MATCHED,
                    RideRequest.Status.ACCEPTED,
                    RideRequest.Status.DRIVER_ARRIVED,
                    RideRequest.Status.STARTED,
                    RideRequest.Status.INTERRUPTED,
                    RideRequest.Status.COMPLETED,
                    RideRequest.Status.CANCELLED,
                }
                now = timezone.now()
                if ride.status not in eligible_statuses:
                    raise ContractError('The ride has not reached a Driver.', code='CONFLICT', status_code=409)
                if ride.status in {RideRequest.Status.COMPLETED, RideRequest.Status.CANCELLED}:
                    if ride.ended_at is None or now > ride.ended_at + timedelta(days=7):
                        raise ContractError('The complaint window has expired.', code='CONFLICT', status_code=409)
                complaint = DriverComplaint.objects.create(
                    ride_request_id=ride.pk,
                    pool_id=pool.pk,
                    driver_id=pool.driver_id,
                    complainant_id=passenger.pk,
                    category=category,
                    description=description,
                    status=DriverComplaint.Status.OPEN,
                )
        except IntegrityError as exc:
            raise ContractError('A complaint already exists for this ride and Driver.', code='CONFLICT', status_code=409) from exc
        return success({
            'id': str(complaint.pk),
            'ride_id': str(complaint.ride_request_id),
            'category': complaint.category,
            'status': complaint.status,
            'created_at': _timestamp(complaint.created_at),
        }, status=status.HTTP_201_CREATED)


class DriverComplaintNoticeListView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL,)

    def get(self, request):
        if set(request.query_params) - {'cursor', 'limit'}:
            raise ContractError(
                'The request contains invalid filters.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Unsupported query parameters.']},
            )
        rows, next_cursor = cursor_page(
            DriverComplaint.objects.filter(
                driver_id=request.user.pk,
                decision=DriverComplaint.Decision.WARNING,
                status=DriverComplaint.Status.RESOLVED,
            ),
            request,
        )
        return success([{
            'category': row.category,
            'admin_message': row.admin_message,
        } for row in rows], meta={'next_cursor': next_cursor})


def _positive_id(value, field):
    if (
        isinstance(value, bool) or not isinstance(value, str)
        or not value.isascii() or not value.isdigit()
        or value.startswith('0') or int(value) < 1
    ):
        raise ContractError(
            'The request contains invalid fields.', code='VALIDATION_ERROR',
            fields={field: ['Must be a positive decimal-string ID.']},
        )
    return int(value)


def _timestamp(value):
    return value.astimezone(datetime_timezone.utc).isoformat().replace('+00:00', 'Z')
