from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.views import APIView

from accounts.models import DriverProfile, UserAccount
from api.exceptions import ContractError
from api.permissions import ContractAccessPermission, FULL
from api.responses import success
from rides.models import NON_TERMINAL_POOL_STATUSES, Pool
from .models import Vehicle


VEHICLE_CAPACITY = {
    Vehicle.VehicleType.PRIVATE_CAR: (1, 7),
    Vehicle.VehicleType.CNG: (1, 3),
    Vehicle.VehicleType.LEGUNA: (8, 14),
    Vehicle.VehicleType.BIKE: (1, 1),
    Vehicle.VehicleType.RICKSHAW: (1, 2),
}


def _validate_vehicle_fields(data, *, partial=False):
    allowed = {'vehicle_type', 'model_name', 'ac_type', 'capacity'}
    extra = set(data) - allowed
    errors = {}
    if extra:
        errors['non_field_errors'] = ['Unsupported fields.']
    # Vehicle model labels are optional. The database column is non-nullable,
    # so an omitted or blank label is stored as an empty string.
    required = (allowed - {'model_name'}) if not partial else set(data)
    for key in required:
        if key not in data:
            errors[key] = ['Required.']
    values = dict(data)
    if 'vehicle_type' in values and values['vehicle_type'] not in Vehicle.VehicleType.values:
        errors['vehicle_type'] = ['Unsupported vehicle type.']
    if 'model_name' in values:
        value = values['model_name']
        if not isinstance(value, str) or len(value) > 100:
            errors['model_name'] = ['Must be a string of at most 100 characters.']
        else:
            values['model_name'] = value.strip()
    elif not partial:
        values['model_name'] = ''
    if 'ac_type' in values and values['ac_type'] not in Vehicle.ACType.values:
        errors['ac_type'] = ['Unsupported AC type.']
    if 'capacity' in values:
        capacity = values['capacity']
        if isinstance(capacity, bool) or not isinstance(capacity, int):
            errors['capacity'] = ['Must be an integer.']
    if not errors and {'vehicle_type', 'capacity'} <= values.keys():
        low, high = VEHICLE_CAPACITY[values['vehicle_type']]
        if not low <= values['capacity'] <= high:
            errors['capacity'] = ['Capacity is outside the range for this vehicle type.']
    vehicle_type = values.get('vehicle_type')
    ac_type = values.get('ac_type')
    if vehicle_type and ac_type:
        valid_ac = (
            ac_type in {Vehicle.ACType.AC, Vehicle.ACType.NON_AC}
            if vehicle_type == Vehicle.VehicleType.PRIVATE_CAR
            else ac_type == Vehicle.ACType.NOT_APPLICABLE
        )
        if not valid_ac:
            errors['ac_type'] = ['AC type must match the vehicle type.']
    if errors:
        raise ContractError(
            'The request contains invalid fields.',
            code='VALIDATION_ERROR',
            fields=errors,
        )
    return values


def _vehicle_data(vehicle):
    return {
        'id': str(vehicle.pk),
        'vehicle_type': vehicle.vehicle_type,
        'model_name': vehicle.model_name,
        'ac_type': vehicle.ac_type,
        'capacity': vehicle.capacity,
        'status': vehicle.status,
    }


class VehicleCreateView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL,)

    def post(self, request):
        values = _validate_vehicle_fields(request.data)
        try:
            with transaction.atomic():
                DriverProfile.objects.get_or_create(user_id=request.user.pk)
                vehicle = Vehicle.objects.create(driver_id=request.user.pk, **values)
        except IntegrityError as exc:
            raise ContractError(
                'A vehicle is already registered for this Driver.',
                code='CONFLICT',
                status_code=409,
            ) from exc
        return success(_vehicle_data(vehicle), status=status.HTTP_201_CREATED)


class OwnVehicleView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL,)

    def get_object(self):
        try:
            return Vehicle.objects.get(driver_id=self.request.user.pk)
        except Vehicle.DoesNotExist as exc:
            raise NotFound() from exc

    def get(self, request):
        return success(_vehicle_data(self.get_object()))

    def patch(self, request):
        values = _validate_vehicle_fields(request.data, partial=True)
        if not values:
            raise ContractError(
                'At least one editable field is required.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['At least one editable field is required.']},
            )
        try:
            with transaction.atomic():
                vehicle = Vehicle.objects.select_for_update().get(driver_id=request.user.pk)
                if vehicle.status == Vehicle.Status.SUSPENDED:
                    raise ContractError('This vehicle cannot be edited.', code='CONFLICT', status_code=409)
                if Pool.objects.filter(vehicle_id=vehicle.pk, status__in=NON_TERMINAL_POOL_STATUSES).exists():
                    raise ContractError('This vehicle cannot be edited while it has an active pool.', code='CONFLICT', status_code=409)
                candidate = {
                    'vehicle_type': values.get('vehicle_type', vehicle.vehicle_type),
                    'capacity': values.get('capacity', vehicle.capacity),
                    'ac_type': values.get('ac_type', vehicle.ac_type),
                }
                _validate_vehicle_fields(candidate)
                for key, value in values.items():
                    setattr(vehicle, key, value)
                vehicle.updated_at = timezone.now()
                vehicle.save(update_fields=[*values.keys(), 'updated_at'])
        except Vehicle.DoesNotExist as exc:
            raise NotFound() from exc
        return success(_vehicle_data(vehicle))
