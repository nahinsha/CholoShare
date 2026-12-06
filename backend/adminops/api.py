from datetime import timezone as datetime_timezone

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.views import APIView

from accounts.models import UserAccount
from api.exceptions import ContractError
from api.pagination import cursor_page
from api.permissions import AdminPermission
from api.responses import success
from rides.models import Pool, PoolMembership
from rides.models import RideRequest, RideStatusHistory
from safety.models import ComplaintNote, DriverComplaint, EmergencyReport, EmergencyReportRide
from vehicles.models import Vehicle
from .models import AdminAuditLog
from .services import admin_cancel_ride, decide_complaint, force_unassign_pool, suspend_user, suspend_vehicle


def _utc(value):
    if value is None:
        return None
    return value.astimezone(datetime_timezone.utc).isoformat().replace('+00:00', 'Z')


def _complaint_data(complaint):
    return {
        'complaint_id': str(complaint.pk),
        'status': complaint.status,
        'decision': complaint.decision,
        'decision_note': complaint.decision_note,
        'admin_message': complaint.admin_message,
        'decided_at': _utc(complaint.decided_at),
    }


def _positive_id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError
    number = int(value)
    if number < 1:
        raise ValueError
    return number


def _required_reason(request):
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
    return reason.strip()


def _same_actor_replay(admin_id, action, target_type, target_id):
    transition_actions = {
        AdminAuditLog.Action.USER_REACTIVATE: (AdminAuditLog.Action.USER_SUSPEND, AdminAuditLog.Action.USER_REACTIVATE),
        AdminAuditLog.Action.USER_SUSPEND: (AdminAuditLog.Action.USER_SUSPEND, AdminAuditLog.Action.USER_REACTIVATE),
        AdminAuditLog.Action.VEHICLE_REACTIVATE: (AdminAuditLog.Action.VEHICLE_SUSPEND, AdminAuditLog.Action.VEHICLE_REACTIVATE),
        AdminAuditLog.Action.VEHICLE_SUSPEND: (AdminAuditLog.Action.VEHICLE_SUSPEND, AdminAuditLog.Action.VEHICLE_REACTIVATE),
    }.get(action, (action,))
    latest = AdminAuditLog.objects.filter(
        action__in=transition_actions,
        target_type=target_type,
        target_id=target_id,
    ).order_by('-created_at', '-pk').first()
    return latest is not None and latest.admin_id == admin_id


def _admin_history(rows):
    return [{
        'id': str(row.pk),
        'from_status': row.from_status,
        'to_status': row.to_status,
        'actor_type': row.actor_type,
        'changed_by_id': str(row.changed_by_id) if row.changed_by_id else None,
        'reason': row.reason,
        'created_at': _utc(row.created_at),
    } for row in rows]


def _admin_ride_detail(ride):
    memberships = list(PoolMembership.objects.filter(
        ride_request_id=ride.pk,
    ).order_by('joined_at', 'pk'))
    pools = Pool.objects.in_bulk({row.pool_id for row in memberships})
    vehicle_ids = {pools[row.pool_id].vehicle_id for row in memberships if row.pool_id in pools}
    vehicles = Vehicle.objects.in_bulk(vehicle_ids)
    participant_ids = {ride.passenger_id}
    participant_ids.update(pools[row.pool_id].driver_id for row in memberships if row.pool_id in pools)
    users = UserAccount.objects.in_bulk(participant_ids)
    history = _admin_history(RideStatusHistory.objects.filter(
        ride_request_id=ride.pk,
    ).order_by('created_at', 'pk'))
    projections = []
    for row in memberships:
        pool = pools.get(row.pool_id)
        vehicle = vehicles.get(pool.vehicle_id) if pool else None
        driver = users.get(pool.driver_id) if pool else None
        if pool is None or vehicle is None or driver is None:
            continue
        projections.append({
            'pool_id': str(pool.pk),
            'pool_status': pool.status,
            'driver': {'id': str(driver.pk), 'full_name': driver.full_name},
            'vehicle': {
                'id': str(vehicle.pk), 'vehicle_type': vehicle.vehicle_type,
                'model_name': vehicle.model_name, 'ac_type': vehicle.ac_type,
                'capacity': vehicle.capacity,
            },
            'seats': row.seats,
            'fare': {
                'subtotal_poisha': row.subtotal_poisha,
                'discount_poisha': row.discount_poisha,
                'final_poisha': row.final_poisha,
            },
            'payment_status': row.payment_status,
            'paid_at': _utc(row.paid_at),
            'joined_at': _utc(row.joined_at),
            'closed_at': _utc(row.closed_at),
            'close_reason': row.close_reason,
        })
    passenger = users.get(ride.passenger_id)
    if passenger is None:
        raise NotFound()
    return {
        'id': str(ride.pk),
        'status': ride.status,
        'passenger': {'id': str(passenger.pk), 'full_name': passenger.full_name},
        'seats': ride.seats,
        'pickup_zone': ride.pickup_zone,
        'destination_zone': ride.destination_zone,
        'distance_m': ride.distance_m,
        'payment_method': ride.payment_method,
        'requested_at': _utc(ride.requested_at),
        'ended_at': _utc(ride.ended_at),
        'completion_flag_code': ride.completion_flag_code,
        'memberships': projections,
        'status_history': history,
    }


def _admin_pool_detail(pool):
    vehicle = Vehicle.objects.filter(pk=pool.vehicle_id).first()
    driver = UserAccount.objects.filter(pk=pool.driver_id).first()
    if vehicle is None or driver is None:
        raise NotFound()
    memberships = list(PoolMembership.objects.filter(
        pool_id=pool.pk,
    ).select_related('ride_request').order_by('joined_at', 'pk'))
    passenger_ids = {member.ride_request.passenger_id for member in memberships}
    passengers = UserAccount.objects.in_bulk(passenger_ids)
    return {
        'id': str(pool.pk),
        'status': pool.status,
        'capacity': pool.capacity_snapshot,
        'seats_taken': pool.seats_taken,
        'created_at': _utc(pool.created_at),
        'closed_at': _utc(pool.closed_at),
        'closed_reason': pool.closed_reason,
        'driver': {'id': str(driver.pk), 'full_name': driver.full_name},
        'vehicle': {
            'id': str(vehicle.pk), 'vehicle_type': vehicle.vehicle_type,
            'model_name': vehicle.model_name, 'ac_type': vehicle.ac_type,
            'capacity': vehicle.capacity, 'status': vehicle.status,
        },
        'memberships': [{
            'ride_id': str(member.ride_request_id),
            'ride_status': member.ride_request.status,
            'passenger': {
                'id': str(member.ride_request.passenger_id),
                'full_name': passengers[member.ride_request.passenger_id].full_name,
            },
            'pickup_zone': member.ride_request.pickup_zone,
            'destination_zone': member.ride_request.destination_zone,
            'seats': member.seats,
            'fare': {
                'subtotal_poisha': member.subtotal_poisha,
                'discount_poisha': member.discount_poisha,
                'final_poisha': member.final_poisha,
            },
            'payment_method': member.ride_request.payment_method,
            'payment_status': member.payment_status,
            'paid_at': _utc(member.paid_at),
            'joined_at': _utc(member.joined_at),
            'closed_at': _utc(member.closed_at),
            'close_reason': member.close_reason,
        } for member in memberships],
        'status_history': _admin_history(RideStatusHistory.objects.filter(
            pool_id=pool.pk,
        ).order_by('created_at', 'pk')),
    }


class UserSuspendView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request, user_id):
        reason = _required_reason(request)
        user, outcome = suspend_user(user_id, admin=request.user, reason=reason)
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'RETRY':
            user, outcome = suspend_user(user_id, admin=request.user, reason=reason)
            if outcome == 'RETRY':
                raise ContractError('The account changed during this operation; retry the request.', code='RETRYABLE', status_code=503)
        if outcome == 'CONFLICT':
            raise ContractError('The account cannot be suspended in its current state.', code='CONFLICT', status_code=409)
        return success({'id': str(user.pk), 'is_suspended': user.suspended_at is not None})


class VehicleSuspendView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request, vehicle_id):
        reason = _required_reason(request)
        vehicle, outcome = suspend_vehicle(vehicle_id, admin=request.user, reason=reason)
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'CONFLICT':
            raise ContractError('The vehicle cannot be suspended in its current state.', code='CONFLICT', status_code=409)
        return success({'id': str(vehicle.pk), 'status': vehicle.status})


class AdminPoolForceUnassignView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request, pool_id):
        reason = _required_reason(request)
        pool, outcome = force_unassign_pool(pool_id, admin=request.user, reason=reason)
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'CONFLICT':
            raise ContractError('The pool cannot be force-unassigned in its current state.', code='CONFLICT', status_code=409)
        return success({'id': str(pool.pk), 'status': pool.status})


class AdminRideCancelView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request, ride_id):
        reason = _required_reason(request)
        ride, outcome = admin_cancel_ride(ride_id, admin=request.user, reason=reason)
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'RETRY':
            ride, outcome = admin_cancel_ride(ride_id, admin=request.user, reason=reason)
        if outcome in {'RETRY', 'CONFLICT'}:
            raise ContractError('The ride cannot be cancelled in its current state.', code='CONFLICT', status_code=409)
        return success({'id': str(ride.pk), 'status': ride.status, 'amount_due_poisha': 0})


class ComplaintDecisionView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request, complaint_id):
        decision = request.data.get('decision')
        if decision not in DriverComplaint.Decision.values:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'decision': ['Choose WARNING, SUSPEND, or NO_ACTION.']},
            )
        expected = {'decision', 'reason', 'decision_note'}
        if decision == DriverComplaint.Decision.WARNING:
            expected.add('admin_message')
        if set(request.data) != expected:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['The request fields do not match the selected decision.']},
            )
        reason = request.data.get('reason')
        note = request.data.get('decision_note')
        message = request.data.get('admin_message') if decision == DriverComplaint.Decision.WARNING else None
        fields = {}
        if not isinstance(reason, str) or not reason.strip():
            fields['reason'] = ['Must be a non-empty string.']
        if not isinstance(note, str) or not note.strip():
            fields['decision_note'] = ['Must be a non-empty string.']
        if decision == DriverComplaint.Decision.WARNING and (not isinstance(message, str) or not message.strip()):
            fields['admin_message'] = ['Must be a non-empty string for WARNING.']
        if fields:
            raise ContractError('The request contains invalid fields.', code='VALIDATION_ERROR', fields=fields)
        complaint, outcome = decide_complaint(
            complaint_id, admin=request.user, decision=decision,
            reason=reason.strip(), decision_note=note.strip(), admin_message=message,
        )
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome in {'CONFLICT', 'RETRY'}:
            raise ContractError('The complaint cannot be decided in its current state.', code='CONFLICT', status_code=409)
        if outcome == 'INVALID_WARNING':
            raise ContractError('A warning requires an Admin message.', code='VALIDATION_ERROR', fields={'admin_message': ['Required for WARNING.']})
        if outcome == 'INVALID_MESSAGE':
            raise ContractError('admin_message is only accepted for WARNING.', code='VALIDATION_ERROR', fields={'admin_message': ['Unsupported for this decision.']})
        return success({
            'id': str(complaint.pk), 'status': complaint.status,
            'decision': complaint.decision, 'decided_at': _utc(complaint.decided_at),
        })


class UserReactivateView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request, user_id):
        reason = _required_reason(request)
        try:
            with transaction.atomic():
                user = UserAccount.objects.select_for_update(no_key=True, of=('self',)).get(pk=user_id)
                if user.role not in (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER):
                    raise NotFound()
                if user.suspended_at is None:
                    if _same_actor_replay(request.user.pk, AdminAuditLog.Action.USER_REACTIVATE, AdminAuditLog.TargetType.USER, user.pk):
                        return success({'id': str(user.pk), 'is_suspended': False})
                    raise ContractError('The account is not suspended.', code='CONFLICT', status_code=409)
                previous_suspended_at = user.suspended_at
                user.suspended_at = None
                user.updated_at = timezone.now()
                user.save(update_fields=['suspended_at', 'updated_at'])
                AdminAuditLog.objects.create(
                    admin_id=request.user.pk,
                    action=AdminAuditLog.Action.USER_REACTIVATE,
                    target_type=AdminAuditLog.TargetType.USER,
                    target_id=user.pk,
                    reason=reason,
                    metadata={
                        'previous_suspended_at': _utc(previous_suspended_at),
                        'suspended_at': None,
                        'account_status': user.status,
                    },
                )
        except UserAccount.DoesNotExist as exc:
            raise NotFound() from exc
        return success({'id': str(user.pk), 'is_suspended': False})


class VehicleReactivateView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request, vehicle_id):
        reason = _required_reason(request)
        try:
            with transaction.atomic():
                vehicle = Vehicle.objects.select_for_update(no_key=True, of=('self',)).get(pk=vehicle_id)
                if vehicle.status == Vehicle.Status.ACTIVE:
                    if _same_actor_replay(request.user.pk, AdminAuditLog.Action.VEHICLE_REACTIVATE, AdminAuditLog.TargetType.VEHICLE, vehicle.pk):
                        return success({'id': str(vehicle.pk), 'status': vehicle.status})
                    raise ContractError('The vehicle is not suspended.', code='CONFLICT', status_code=409)
                previous_status = vehicle.status
                now = timezone.now()
                vehicle.status = Vehicle.Status.ACTIVE
                vehicle.status_changed_at = now
                vehicle.updated_at = now
                vehicle.save(update_fields=['status', 'status_changed_at', 'updated_at'])
                AdminAuditLog.objects.create(
                    admin_id=request.user.pk,
                    action=AdminAuditLog.Action.VEHICLE_REACTIVATE,
                    target_type=AdminAuditLog.TargetType.VEHICLE,
                    target_id=vehicle.pk,
                    reason=reason,
                    metadata={'previous_status': previous_status, 'new_status': vehicle.status},
                )
        except Vehicle.DoesNotExist as exc:
            raise NotFound() from exc
        return success({'id': str(vehicle.pk), 'status': vehicle.status})


class AdminEmergencyResolveView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request, report_id):
        reason = _required_reason(request)
        try:
            with transaction.atomic():
                report = EmergencyReport.objects.select_for_update(no_key=True, of=('self',)).get(pk=report_id)
                if report.resolved_at is not None:
                    if report.resolved_by_id == request.user.pk:
                        return success({
                            'id': str(report.pk),
                            'resolved_at': _utc(report.resolved_at),
                            'resolved_by': str(report.resolved_by_id),
                        })
                    raise ContractError('The emergency report is already resolved.', code='CONFLICT', status_code=409)
                now = timezone.now()
                report.resolved_at = now
                report.resolved_by_id = request.user.pk
                report.save(update_fields=['resolved_at', 'resolved_by'])
                AdminAuditLog.objects.create(
                    admin_id=request.user.pk,
                    action=AdminAuditLog.Action.EMERGENCY_RESOLVE,
                    target_type=AdminAuditLog.TargetType.EMERGENCY_REPORT,
                    target_id=report.pk,
                    reason=reason,
                    metadata={'previous_status': 'OPEN', 'new_status': 'RESOLVED'},
                    emergency_report=report,
                )
        except EmergencyReport.DoesNotExist as exc:
            raise NotFound() from exc
        return success({
            'id': str(report.pk),
            'resolved_at': _utc(report.resolved_at),
            'resolved_by': str(report.resolved_by_id),
        })


class AdminUsersView(APIView):
    permission_classes = [AdminPermission]

    def get(self, request):
        allowed_params = {'ride_id', 'pool_id', 'cursor', 'limit'}
        if set(request.query_params) - allowed_params:
            raise ContractError(
                'The request contains invalid filters.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Unsupported query parameters.']},
            )
        ride_values = request.query_params.getlist('ride_id')
        pool_values = request.query_params.getlist('pool_id')
        if len(ride_values) > 1 or len(pool_values) > 1:
            raise ContractError(
                'Supply each context filter at most once.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Duplicate context filters are not accepted.']},
            )
        ride_id = ride_values[0] if ride_values else None
        pool_id = pool_values[0] if pool_values else None
        if bool(ride_id) == bool(pool_id):
            raise ContractError(
                'Supply exactly one ride_id or pool_id filter.',
                code='VALIDATION_ERROR',
                fields={'ride_id': ['Exactly one of ride_id or pool_id is required.']},
            )
        selected_id = ride_id if ride_id is not None else pool_id
        try:
            object_id = _positive_id(selected_id)
        except (TypeError, ValueError):
            key = 'ride_id' if ride_id is not None else 'pool_id'
            raise ContractError(
                'The request contains invalid filters.',
                code='VALIDATION_ERROR',
                fields={key: ['Must be a positive decimal ID.']},
            )

        if ride_id is not None:
            ride = RideRequest.objects.filter(pk=object_id).only('pk', 'passenger_id').first()
            if ride is None:
                raise NotFound()
            related_pool_ids = PoolMembership.objects.filter(
                ride_request_id=ride.pk,
            ).values_list('pool_id', flat=True)
            passenger_ids = PoolMembership.objects.filter(
                pool_id__in=related_pool_ids,
            ).values_list('ride_request__passenger_id', flat=True)
            driver_ids = Pool.objects.filter(
                pk__in=related_pool_ids,
            ).values_list('driver_id', flat=True)
            participant_ids = Q(pk=ride.passenger_id) | Q(pk__in=passenger_ids) | Q(pk__in=driver_ids)
        else:
            pool = Pool.objects.filter(pk=object_id).only('pk', 'driver_id').first()
            if pool is None:
                raise NotFound()
            passenger_ids = PoolMembership.objects.filter(
                pool_id=pool.pk,
            ).values_list('ride_request__passenger_id', flat=True)
            participant_ids = Q(pk=pool.driver_id) | Q(pk__in=passenger_ids)

        rows, next_cursor = cursor_page(UserAccount.objects.filter(participant_ids), request)
        return success(
            [{
                'id': str(user.pk),
                'full_name': user.full_name,
                'role': user.role,
                'account_status': user.status,
                'is_suspended': user.suspended_at is not None,
            } for user in rows],
            meta={'next_cursor': next_cursor},
        )


class AdminRideDetailView(APIView):
    permission_classes = [AdminPermission]

    def get(self, request, ride_id):
        if request.query_params:
            raise ContractError('This detail endpoint does not accept filters.', code='VALIDATION_ERROR')
        ride = RideRequest.objects.filter(pk=ride_id).first()
        if ride is None:
            raise NotFound()
        return success(_admin_ride_detail(ride))


class AdminPoolDetailView(APIView):
    permission_classes = [AdminPermission]

    def get(self, request, pool_id):
        if request.query_params:
            raise ContractError('This detail endpoint does not accept filters.', code='VALIDATION_ERROR')
        pool = Pool.objects.filter(pk=pool_id).first()
        if pool is None:
            raise NotFound()
        return success(_admin_pool_detail(pool))


class AdminEmergencyQueueView(APIView):
    permission_classes = [AdminPermission]

    def get(self, request):
        rows, next_cursor = cursor_page(EmergencyReport.objects.all(), request)
        return success(
            [{
                'id': str(report.pk),
                'category': report.category,
                'reported_by_id': str(report.reported_by_id),
                'created_at': _utc(report.created_at),
                'resolved_at': _utc(report.resolved_at),
                'status': 'RESOLVED' if report.resolved_at else 'OPEN',
            } for report in rows],
            meta={'next_cursor': next_cursor},
        )


class AdminAuditLogView(APIView):
    permission_classes = [AdminPermission]

    def get(self, request):
        rows, next_cursor = cursor_page(AdminAuditLog.objects.all(), request)
        return success(
            [{
                'id': str(entry.pk),
                'action': entry.action,
                'target_type': entry.target_type,
                'target_id': str(entry.target_id),
                'reason': entry.reason,
                'created_at': _utc(entry.created_at),
            } for entry in rows],
            meta={'next_cursor': next_cursor},
        )


class ComplaintReviewView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request, complaint_id):
        if request.data:
            raise ContractError(
                'This command does not accept a request body.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Request body must be empty.']},
            )
        try:
            with transaction.atomic():
                complaint = DriverComplaint.objects.select_for_update().get(pk=complaint_id)
                if complaint.status == DriverComplaint.Status.OPEN:
                    complaint.status = DriverComplaint.Status.UNDER_REVIEW
                    complaint.save(update_fields=['status'])
                elif complaint.status != DriverComplaint.Status.UNDER_REVIEW:
                    raise ContractError('The complaint cannot enter review in its current state.', code='CONFLICT', status_code=409)
        except DriverComplaint.DoesNotExist as exc:
            raise NotFound() from exc
        return success(_complaint_data(complaint))


class ComplaintNoteCreateView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request, complaint_id):
        if set(request.data) != {'note'}:
            raise ContractError(
                'The request contains invalid fields.',
                code='VALIDATION_ERROR',
                fields={'note': ['Required.']},
            )
        note_text = request.data.get('note')
        if not isinstance(note_text, str) or not note_text.strip():
            raise ContractError(
                'The request contains invalid fields.',
                code='VALIDATION_ERROR',
                fields={'note': ['Must be non-empty.']},
            )
        try:
            with transaction.atomic():
                complaint = DriverComplaint.objects.select_for_update().get(pk=complaint_id)
                if complaint.status == DriverComplaint.Status.RESOLVED:
                    raise ContractError('Notes may only be added to unresolved complaints.', code='CONFLICT', status_code=409)
                note = ComplaintNote.objects.create(
                    complaint_id=complaint.pk,
                    admin_id=request.user.pk,
                    note=note_text,
                )
        except DriverComplaint.DoesNotExist as exc:
            raise NotFound() from exc
        return success({
            'id': str(note.pk),
            'complaint_id': str(note.complaint_id),
            'admin_id': str(note.admin_id),
            'note': note.note,
            'created_at': _utc(note.created_at),
        }, status=status.HTTP_201_CREATED)


def _audit_sensitive(admin, target_id, reason, *, outcome, complaint=None, emergency=None):
    return AdminAuditLog.objects.create(
        admin_id=admin.pk,
        action=AdminAuditLog.Action.SENSITIVE_ACCESS,
        target_type=AdminAuditLog.TargetType.USER,
        target_id=target_id,
        reason=reason,
        metadata={'outcome': outcome},
        complaint=complaint,
        emergency_report=emergency,
    )


class SensitiveAccessView(APIView):
    permission_classes = [AdminPermission]

    def post(self, request):
        expected = {'target_user_id', 'field', 'reason'}
        present_incidents = {'complaint_id', 'emergency_report_id'} & set(request.data)
        supplied_exactly_one = len(present_incidents) == 1
        allowed = expected | {'complaint_id', 'emergency_report_id'}
        fields = {}
        if set(request.data) - allowed:
            fields['non_field_errors'] = ['Unsupported fields.']
        if not expected <= set(request.data):
            fields.update({key: ['Required.'] for key in expected - set(request.data)})
        if not supplied_exactly_one:
            fields['complaint_id'] = ['Supply exactly one incident reference.']
        field_name = request.data.get('field')
        if field_name not in {'phone', 'gender'}:
            fields['field'] = ['Choose one permitted field.']
        reason = request.data.get('reason')
        if not isinstance(reason, str) or not reason.strip():
            fields['reason'] = ['Must be non-empty.']
        try:
            target_id = _positive_id(request.data.get('target_user_id'))
        except (TypeError, ValueError):
            target_id = 0
            fields['target_user_id'] = ['Must be a positive decimal ID.']
        try:
            incident_id = _positive_id(request.data.get(next(iter(present_incidents)))) if supplied_exactly_one else 0
        except (TypeError, ValueError):
            incident_id = 0
            fields[next(iter(present_incidents), 'complaint_id')] = ['Must be a positive decimal ID.']

        if fields:
            # Pre-validation failures use the schema's FAILED/no-reference audit form.
            with transaction.atomic():
                _audit_sensitive(
                    request.user,
                    target_id,
                    reason.strip() if isinstance(reason, str) and reason.strip() else 'Invalid sensitive-access request',
                    outcome='FAILED',
                )
            raise ContractError('The request contains invalid fields.', code='VALIDATION_ERROR', fields=fields)

        complaint = None
        emergency = None
        incident_found = False
        if 'complaint_id' in present_incidents:
            complaint = DriverComplaint.objects.filter(pk=incident_id).first()
            incident_found = complaint is not None
            eligible = bool(complaint and target_id in {complaint.complainant_id, complaint.driver_id})
        else:
            emergency = EmergencyReport.objects.filter(pk=incident_id).first()
            incident_found = emergency is not None
            eligible = False
            if emergency:
                pool = Pool.objects.filter(pk=emergency.pool_id).first()
                ride_ids = EmergencyReportRide.objects.filter(
                    emergency_report_id=incident_id,
                ).values_list('ride_request_id', flat=True)
                eligible = bool(
                    target_id == emergency.reported_by_id
                    or (pool and target_id == pool.driver_id)
                    or RideRequest.objects.filter(pk__in=ride_ids, passenger_id=target_id).exists()
                )

        target_exists = UserAccount.objects.filter(pk=target_id).only('pk', 'role').first()
        eligible = bool(eligible and target_exists and target_exists.role != UserAccount.Role.ADMIN)
        if not incident_found:
            with transaction.atomic():
                _audit_sensitive(
                    request.user,
                    target_id,
                    reason.strip(),
                    outcome='FAILED',
                )
            raise NotFound()
        if not eligible:
            with transaction.atomic():
                _audit_sensitive(
                    request.user,
                    target_id,
                    reason.strip(),
                    outcome='DENIED',
                    complaint=complaint,
                    emergency=emergency,
                )
            raise NotFound()

        with transaction.atomic():
            _audit_sensitive(
                request.user,
                target_id,
                reason.strip(),
                outcome='GRANTED',
                complaint=complaint,
                emergency=emergency,
            )
            selected_value = UserAccount.objects.filter(pk=target_id).values_list(field_name, flat=True).get()
        return success({field_name: selected_value})
