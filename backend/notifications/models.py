from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from rides.models import Pool, RideRequest


class Notification(models.Model):
    class Type(models.TextChoices):
        DRIVER_NEW_PASSENGER = 'DRIVER_NEW_PASSENGER'
        TRIP_INTERRUPTED = 'TRIP_INTERRUPTED'
        PHONE_CHANGED = 'PHONE_CHANGED'
        DRIVER_POOL_ASSIGNED = 'DRIVER_POOL_ASSIGNED'
        PASSENGER_DRIVER_UNAVAILABLE = 'PASSENGER_DRIVER_UNAVAILABLE'

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    type = models.CharField(max_length=28, choices=Type.choices)
    pool = models.ForeignKey(Pool, null=True, blank=True, on_delete=models.PROTECT)
    ride_request = models.ForeignKey(RideRequest, null=True, blank=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(db_default=Now())
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'notification'
        indexes = [
            models.Index(fields=['recipient', '-created_at'], name='ix_notif_recipient_created'),
            models.Index(fields=['recipient'], condition=Q(read_at__isnull=True), name='ix_notification_unread'),
            models.Index(fields=['created_at'], name='ix_notification_retention'),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(type__in=['DRIVER_NEW_PASSENGER', 'TRIP_INTERRUPTED', 'PHONE_CHANGED', 'DRIVER_POOL_ASSIGNED', 'PASSENGER_DRIVER_UNAVAILABLE']), name='ck_notification_type'),
            models.CheckConstraint(
                condition=(Q(type='DRIVER_POOL_ASSIGNED', pool_id__isnull=False, ride_request_id__isnull=True)
                           | Q(type='PASSENGER_DRIVER_UNAVAILABLE', pool_id__isnull=True, ride_request_id__isnull=False)
                           | (~Q(type__in=['DRIVER_POOL_ASSIGNED', 'PASSENGER_DRIVER_UNAVAILABLE']))),
                name='ck_notification_m1_reference',
            ),
        ]
