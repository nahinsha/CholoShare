from datetime import timezone as datetime_timezone

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.views import APIView

from accounts.models import UserAccount
from api.exceptions import ContractError
from api.pagination import cursor_page
from api.permissions import ContractAccessPermission, FULL
from api.responses import success
from safety.models import EmergencyReport, EmergencyReportRide
from .models import Notification


def _timestamp(value):
    if value is None:
        return None
    return value.astimezone(datetime_timezone.utc).isoformat().replace('+00:00', 'Z')


def _notification_data(notification):
    data = {
        'id': str(notification.pk),
        'type': notification.type,
        'pool_id': str(notification.pool_id) if notification.pool_id is not None else None,
        'ride_request_id': str(notification.ride_request_id) if notification.ride_request_id is not None else None,
        'created_at': _timestamp(notification.created_at),
        'read_at': _timestamp(notification.read_at),
    }
    if notification.type == Notification.Type.TRIP_INTERRUPTED and notification.ride_request_id is not None:
        report_ids = EmergencyReportRide.objects.filter(
            ride_request_id=notification.ride_request_id,
        ).values_list('emergency_report_id', flat=True)
        data['emergency_categories'] = list(
            EmergencyReport.objects.filter(pk__in=report_ids)
            .order_by('created_at', 'pk')
            .values_list('category', flat=True)
        )
    return data


class NotificationListView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_modes = (FULL,)

    def get(self, request):
        rows, next_cursor = cursor_page(
            Notification.objects.filter(recipient_id=request.user.pk),
            request,
        )
        return success(
            [_notification_data(row) for row in rows],
            meta={'next_cursor': next_cursor},
        )


class NotificationReadView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_modes = (FULL,)

    def post(self, request, notification_id):
        if request.data:
            raise ContractError(
                'This command does not accept a request body.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Request body must be empty.']},
            )
        try:
            with transaction.atomic():
                notification = Notification.objects.select_for_update().get(
                    pk=notification_id,
                    recipient_id=request.user.pk,
                )
                if notification.read_at is None:
                    notification.read_at = timezone.now()
                    notification.save(update_fields=['read_at'])
        except Notification.DoesNotExist as exc:
            raise NotFound() from exc
        return success(_notification_data(notification), status=status.HTTP_200_OK)
