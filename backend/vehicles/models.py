from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now


class Vehicle(models.Model):
    class VehicleType(models.TextChoices):
        PRIVATE_CAR = 'PRIVATE_CAR'
        CNG = 'CNG'
        LEGUNA = 'LEGUNA'
        BIKE = 'BIKE'
        RICKSHAW = 'RICKSHAW'

    class ACType(models.TextChoices):
        AC = 'AC'
        NON_AC = 'NON_AC'
        NOT_APPLICABLE = 'NOT_APPLICABLE'

    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE'
        SUSPENDED = 'SUSPENDED'

    driver = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    vehicle_type = models.CharField(max_length=11, choices=VehicleType.choices)
    model_name = models.CharField(max_length=100)
    ac_type = models.CharField(max_length=14, choices=ACType.choices)
    capacity = models.SmallIntegerField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    status_changed_at = models.DateTimeField(db_default=Now())
    created_at = models.DateTimeField(db_default=Now())
    updated_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = 'vehicle'
        constraints = [
            models.UniqueConstraint(fields=['id', 'driver'], name='uq_vehicle_id_driver'),
            models.CheckConstraint(condition=Q(vehicle_type__in=['PRIVATE_CAR', 'CNG', 'LEGUNA', 'BIKE', 'RICKSHAW']), name='ck_v_type'),
            models.CheckConstraint(condition=Q(ac_type__in=['AC', 'NON_AC', 'NOT_APPLICABLE']), name='ck_v_ac_type'),
            models.CheckConstraint(
                condition=(Q(vehicle_type='PRIVATE_CAR', capacity__gte=1, capacity__lte=7)
                           | Q(vehicle_type='CNG', capacity__gte=1, capacity__lte=3)
                           | Q(vehicle_type='LEGUNA', capacity__gte=8, capacity__lte=14)
                           | Q(vehicle_type='BIKE', capacity=1)
                           | Q(vehicle_type='RICKSHAW', capacity__gte=1, capacity__lte=2)),
                name='ck_v1_capacity',
            ),
            models.CheckConstraint(
                condition=(Q(vehicle_type='PRIVATE_CAR', ac_type__in=['AC', 'NON_AC'])
                           | (~Q(vehicle_type='PRIVATE_CAR') & Q(ac_type='NOT_APPLICABLE'))),
                name='ck_v2_ac_consistency',
            ),
            models.CheckConstraint(condition=Q(status__in=['ACTIVE', 'SUSPENDED']), name='ck_v_status'),
        ]
