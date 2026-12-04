from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Now


class EmergencyReport(models.Model):
    class Category(models.TextChoices):
        VEHICLE_BREAKDOWN = 'VEHICLE_BREAKDOWN'
        ACCIDENT = 'ACCIDENT'
        DRIVER_HEALTH_ISSUE = 'DRIVER_HEALTH_ISSUE'
        ROAD_BLOCK = 'ROAD_BLOCK'
        OTHER_EMERGENCY = 'OTHER_EMERGENCY'

    pool_id = models.BigIntegerField()
    reported_by_id = models.BigIntegerField()
    category = models.CharField(max_length=20, choices=Category.choices)
    description = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(db_default=Now())
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, db_column='resolved_by_id', related_name='resolved_emergency_reports')

    class Meta:
        db_table = 'emergency_report'
        indexes = [
            models.Index(fields=['resolved_at'], condition=Q(resolved_at__isnull=True), name='ix_emergency_unresolved'),
            models.Index(fields=['reported_by_id'], condition=Q(resolved_at__isnull=True), name='ix_emergency_reporter_open'),
            models.Index(fields=['pool_id'], name='ix_emergency_pool'),
        ]
        constraints = [
            models.UniqueConstraint(fields=['id', 'pool_id'], name='uq_emergency_id_pool'),
            models.CheckConstraint(condition=Q(category__in=['VEHICLE_BREAKDOWN', 'ACCIDENT', 'DRIVER_HEALTH_ISSUE', 'ROAD_BLOCK', 'OTHER_EMERGENCY']), name='ck_e_category'),
            models.CheckConstraint(condition=(Q(resolved_at__isnull=True, resolved_by__isnull=True) | Q(resolved_at__isnull=False, resolved_by__isnull=False)), name='ck_e_resolution_pair'),
        ]


class EmergencyReportRide(models.Model):
    emergency_report_id = models.BigIntegerField()
    pool_id = models.BigIntegerField()
    ride_request_id = models.BigIntegerField()
    pk = models.CompositePrimaryKey('emergency_report_id', 'ride_request_id')

    class Meta:
        db_table = 'emergency_report_ride'
        indexes = [models.Index(fields=['ride_request_id'], name='ix_emergency_ride')]


class DriverComplaint(models.Model):
    class Category(models.TextChoices):
        RUDE_OR_INAPPROPRIATE_BEHAVIOUR = 'RUDE_OR_INAPPROPRIATE_BEHAVIOUR'
        UNSAFE_DRIVING = 'UNSAFE_DRIVING'
        OVERCHARGING = 'OVERCHARGING'
        HARASSMENT = 'HARASSMENT'
        PICKUP_RELATED_ISSUE = 'PICKUP_RELATED_ISSUE'
        OTHER = 'OTHER'

    class Status(models.TextChoices):
        OPEN = 'OPEN'
        UNDER_REVIEW = 'UNDER_REVIEW'
        RESOLVED = 'RESOLVED'

    class Decision(models.TextChoices):
        WARNING = 'WARNING'
        SUSPEND = 'SUSPEND'
        NO_ACTION = 'NO_ACTION'

    ride_request_id = models.BigIntegerField()
    pool_id = models.BigIntegerField()
    driver_id = models.BigIntegerField()
    complainant_id = models.BigIntegerField()
    category = models.CharField(max_length=35, choices=Category.choices)
    description = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(db_default=Now())
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    decision = models.CharField(max_length=9, choices=Decision.choices, null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, db_column='decided_by_id', related_name='decided_complaints')
    decision_note = models.TextField(null=True, blank=True)
    admin_message = models.TextField(null=True, blank=True)
    internal_notes = models.TextField(null=True, blank=True)

    class Meta:
        db_table = 'driver_complaint'
        indexes = [
            models.Index(fields=['driver_id'], condition=~Q(status='RESOLVED'), name='ix_complaint_open_driver'),
            models.Index(fields=['complainant_id'], condition=~Q(status='RESOLVED'), name='ix_complaint_open_user'),
            models.Index(fields=['status'], name='ix_complaint_status'),
            models.Index(fields=['decided_at'], name='ix_complaint_decided'),
        ]
        constraints = [
            models.UniqueConstraint(fields=['ride_request_id', 'driver_id'], name='uq_complaint_ride_driver'),
            models.CheckConstraint(condition=Q(category__in=['RUDE_OR_INAPPROPRIATE_BEHAVIOUR', 'UNSAFE_DRIVING', 'OVERCHARGING', 'HARASSMENT', 'PICKUP_RELATED_ISSUE', 'OTHER']), name='ck_c_category'),
            models.CheckConstraint(condition=Q(status__in=['OPEN', 'UNDER_REVIEW', 'RESOLVED']), name='ck_c_status'),
            models.CheckConstraint(condition=Q(decision__in=['WARNING', 'SUSPEND', 'NO_ACTION']) | Q(decision__isnull=True), name='ck_c_decision'),
            models.CheckConstraint(
                condition=(Q(status='RESOLVED', decision__isnull=False, decided_at__isnull=False, decided_by__isnull=False, decision_note__isnull=False)
                           | Q(status__in=['OPEN', 'UNDER_REVIEW'], decision__isnull=True, decided_at__isnull=True, decided_by__isnull=True, decision_note__isnull=True)),
                name='ck_c1_decision_state',
            ),
            models.CheckConstraint(condition=Q(decision_note__isnull=True) | ~Q(decision_note__regex=r'^\s*$'), name='ck_c2_note_nonblank'),
            models.CheckConstraint(
                condition=(Q(decision='WARNING', admin_message__isnull=False) | (~Q(decision='WARNING') & Q(admin_message__isnull=True))),
                name='ck_c3_warning_message',
            ),
            models.CheckConstraint(condition=Q(admin_message__isnull=True) | ~Q(admin_message__regex=r'^\s*$'), name='ck_c_admin_message_nonblank'),
        ]


class ComplaintNote(models.Model):
    complaint = models.ForeignKey(DriverComplaint, on_delete=models.PROTECT)
    admin = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    note = models.TextField()
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = 'complaint_note'
