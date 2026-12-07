"""Driver GPS update endpoint for an owned active pool."""

import math
from datetime import timezone as datetime_timezone

from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.views import APIView

from accounts.models import UserAccount
from api.exceptions import ContractError
from api.permissions import ContractAccessPermission, FULL, TRIP_RESOLUTION
from api.responses import success
from .location_services import update_pool_location


class PoolLocationUpdateView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL, TRIP_RESOLUTION)

    def post(self, request, pool_id):
        expected = {'latitude', 'longitude', 'accuracy_m', 'sampled_at'}
        if not isinstance(request.data, dict) or set(request.data) != expected:
            raise ContractError(
                'The location update contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Send latitude, longitude, accuracy_m and sampled_at only.']},
            )
        fields = {}
        values = {}
        for name, low, high in (
            ('latitude', -90, 90), ('longitude', -180, 180), ('accuracy_m', 0, 100),
        ):
            value = request.data[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
                fields[name] = ['Must be numeric and within the supported range.']
            else:
                values[name] = float(value)
        sampled_at = request.data['sampled_at']
        if not isinstance(sampled_at, str) or (sampled_at := parse_datetime(sampled_at)) is None or sampled_at.utcoffset() is None:
            fields['sampled_at'] = ['Must be a timezone-aware ISO 8601 timestamp.']
        else:
            values['sampled_at'] = sampled_at.astimezone(datetime_timezone.utc)
        if fields:
            raise ContractError('The location update contains invalid fields.', code='VALIDATION_ERROR', fields=fields)
        try:
            result = update_pool_location(
                pool_id=pool_id, driver_id=request.user.pk,
                latitude=values['latitude'], longitude=values['longitude'],
                accuracy_m=values['accuracy_m'], sampled_at=values['sampled_at'],
            )
        except ValueError as exc:
            raise ContractError(str(exc), code='VALIDATION_ERROR', fields={'sampled_at': [str(exc)]}) from exc
        result['received_at'] = result['received_at'].astimezone(datetime_timezone.utc).isoformat().replace('+00:00', 'Z')
        return success(result, status=status.HTTP_200_OK)
