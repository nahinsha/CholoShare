from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Now

from dbfields import InetAddressField

class AdminAuditLog(models.Model):
    class Action(models.TextChoices):
        RIDE_CANCEL = 'RIDE_CANCEL'
        POOL_FORCE_UNASSIGN = 'POOL_FORCE_UNASSIGN'
        VEHICLE_SUSPEND = 'VEHICLE_SUSPEND'
        VEHICLE_REACTIVATE = 'VEHICLE_REACTIVATE'
        USER_SUSPEND = 'USER_SUSPEND'
        USER_REACTIVATE = 'USER_REACTIVATE'
        EMERGENCY_RESOLVE = 'EMERGENCY_RESOLVE'
        COMPLAINT_DECISION = 'COMPLAINT_DECISION'
        SENSITIVE_ACCESS = 'SENSITIVE_ACCESS'
        SERVICE_AREA_UPDATE = 'SERVICE_AREA_UPDATE'

    class TargetType(models.TextChoices):
        RIDE_REQUEST = 'RIDE_REQUEST'
        POOL = 'POOL'
        VEHICLE = 'VEHICLE'
        USER = 'USER'
        EMERGENCY_REPORT = 'EMERGENCY_REPORT'
        DRIVER_COMPLAINT = 'DRIVER_COMPLAINT'
        SERVICE_AREA = 'SERVICE_AREA'

    admin = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='admin_audit_entries')
    action = models.CharField(max_length=20, choices=Action.choices)
    target_type = models.CharField(max_length=20, choices=TargetType.choices)
    target_id = models.BigIntegerField()
    reason = models.TextField()
    metadata = models.JSONField(default=dict)
    complaint = models.ForeignKey('safety.DriverComplaint', null=True, blank=True, on_delete=models.PROTECT, db_column='complaint_id', related_name='sensitive_access_audits')
    emergency_report = models.ForeignKey('safety.EmergencyReport', null=True, blank=True, on_delete=models.PROTECT, db_column='emergency_report_id', related_name='sensitive_access_audits')
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = 'admin_audit_log'
        indexes = [
            models.Index(fields=['target_type', 'target_id'], name='ix_audit_target'),
            models.Index(fields=['admin', 'created_at'], name='ix_audit_admin_created'),
            models.Index(fields=['action', 'created_at'], name='ix_audit_action_created'),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(action__in=['RIDE_CANCEL', 'POOL_FORCE_UNASSIGN', 'VEHICLE_SUSPEND', 'VEHICLE_REACTIVATE', 'USER_SUSPEND', 'USER_REACTIVATE', 'EMERGENCY_RESOLVE', 'COMPLAINT_DECISION', 'SENSITIVE_ACCESS', 'SERVICE_AREA_UPDATE']), name='ck_audit_action'),
            models.CheckConstraint(condition=Q(target_type__in=['RIDE_REQUEST', 'POOL', 'VEHICLE', 'USER', 'EMERGENCY_REPORT', 'DRIVER_COMPLAINT', 'SERVICE_AREA']), name='ck_audit_target_type'),
            models.CheckConstraint(condition=~Q(reason__regex=r'^\s*$'), name='ck_audit_reason_nonblank'),
            models.CheckConstraint(condition=Q(action='RIDE_CANCEL', target_type='RIDE_REQUEST')
                | Q(action='POOL_FORCE_UNASSIGN', target_type='POOL')
                | Q(action__in=['VEHICLE_SUSPEND', 'VEHICLE_REACTIVATE'], target_type='VEHICLE')
                | Q(action__in=['USER_SUSPEND', 'USER_REACTIVATE', 'SENSITIVE_ACCESS'], target_type='USER')
                | Q(action='EMERGENCY_RESOLVE', target_type='EMERGENCY_REPORT')
                | Q(action='COMPLAINT_DECISION', target_type='DRIVER_COMPLAINT')
                | Q(action='SERVICE_AREA_UPDATE', target_type='SERVICE_AREA'), name='ck_audit_action_target'),
            models.CheckConstraint(condition=Q(metadata__contains={}), name='ck_audit_metadata_object'),
            models.CheckConstraint(condition=~Q(metadata__has_key='incident_ref'), name='ck_audit_no_incident_ref'),
            models.CheckConstraint(
                condition=(~Q(action='SENSITIVE_ACCESS') & Q(complaint__isnull=True, emergency_report__isnull=True))
                | (Q(action='SENSITIVE_ACCESS', metadata__outcome__in=['GRANTED', 'DENIED', 'FAILED'], complaint__isnull=False, emergency_report__isnull=True))
                | (Q(action='SENSITIVE_ACCESS', metadata__outcome__in=['GRANTED', 'DENIED', 'FAILED'], complaint__isnull=True, emergency_report__isnull=False))
                | (Q(action='SENSITIVE_ACCESS', metadata__outcome='FAILED', complaint__isnull=True, emergency_report__isnull=True)),
                name='ck_audit_incident_refs',
            ),
        ]


class SecurityEvent(models.Model):
    class Method(models.TextChoices):
        GET = 'GET'
        POST = 'POST'
        PUT = 'PUT'
        PATCH = 'PATCH'
        DELETE = 'DELETE'
        HEAD = 'HEAD'
        OPTIONS = 'OPTIONS'

    class EventType(models.TextChoices):
        UNAUTHENTICATED_ACCESS = 'UNAUTHENTICATED_ACCESS'
        ADMIN_ENDPOINT_DENIED = 'ADMIN_ENDPOINT_DENIED'
        OTHER_UNAUTHORIZED = 'OTHER_UNAUTHORIZED'

    ip = InetAddressField()
    endpoint = models.CharField(max_length=255)
    method = models.CharField(max_length=7, choices=Method.choices)
    event_type = models.CharField(max_length=25, choices=EventType.choices)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    status_code = models.SmallIntegerField()
    minute_bucket = models.DateTimeField()
    attempt_count = models.IntegerField()
    unauthenticated_count = models.IntegerField(default=0)
    admin_denied_count = models.IntegerField(default=0)
    other_count = models.IntegerField(default=0)
    first_seen_at = models.DateTimeField(db_default=Now())
    last_seen_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = 'security_event'
        constraints = [
            models.UniqueConstraint(fields=['ip', 'endpoint', 'minute_bucket'], name='uq_security_event_ip_endpoint_minute'),
            models.CheckConstraint(condition=Q(method__in=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS']), name='ck_s_method'),
            models.CheckConstraint(condition=Q(event_type__in=['UNAUTHENTICATED_ACCESS', 'ADMIN_ENDPOINT_DENIED', 'OTHER_UNAUTHORIZED']), name='ck_s_event_type'),
            models.CheckConstraint(condition=Q(minute_bucket__second=0), name='ck_s1_minute_bucket'),
            models.CheckConstraint(condition=Q(attempt_count__gte=1), name='ck_s_attempt_min'),
            models.CheckConstraint(condition=Q(attempt_count=F('unauthenticated_count') + F('admin_denied_count') + F('other_count')), name='ck_s2_event_counts'),
            models.CheckConstraint(condition=Q(unauthenticated_count__gte=0, admin_denied_count__gte=0, other_count__gte=0), name='ck_s_count_nonnegative'),
            models.CheckConstraint(condition=Q(event_type='UNAUTHENTICATED_ACCESS', user__isnull=True) | ~Q(event_type='UNAUTHENTICATED_ACCESS'), name='ck_s3_unauth_user'),
            models.CheckConstraint(condition=~Q(event_type='ADMIN_ENDPOINT_DENIED') | Q(user__isnull=False), name='ck_s3_admin_user'),
            models.CheckConstraint(condition=(Q(event_type='UNAUTHENTICATED_ACCESS', unauthenticated_count__gte=1)
                | Q(event_type='ADMIN_ENDPOINT_DENIED', admin_denied_count__gte=1)
                | Q(event_type='OTHER_UNAUTHORIZED', other_count__gte=1)), name='ck_s4_first_type_count'),
        ]
