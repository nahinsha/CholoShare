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


class EmergencyCompletionProposal(models.Model):
    class Status(models.TextChoices):
        PENDING = 'PENDING'
        CONFIRMED = 'CONFIRMED'
        WITHDRAWN = 'WITHDRAWN'
        SYSTEM_CLOSED = 'SYSTEM_CLOSED'

    class ActorType(models.TextChoices):
        DRIVER = 'DRIVER'
        PASSENGER = 'PASSENGER'
        SYSTEM = 'SYSTEM'

    pool_id = models.BigIntegerField()
    ride_request_id = models.BigIntegerField()
    driver_id = models.BigIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    proposed_at = models.DateTimeField(db_default=Now())
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by_type = models.CharField(max_length=9, choices=ActorType.choices, null=True, blank=True)
    closed_by_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        db_column='closed_by_user_id', related_name='closed_emergency_completion_proposals',
    )
    close_reason_code = models.CharField(max_length=32, null=True, blank=True)

    class Meta:
        db_table = 'emergency_completion_proposal'
        indexes = [
            models.Index(fields=['pool_id', 'ride_request_id'], name='ix_ecp_pool_ride'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=['PENDING', 'CONFIRMED', 'WITHDRAWN', 'SYSTEM_CLOSED']),
                name='ck_ecp_status',
            ),
            models.CheckConstraint(
                condition=(
                    Q(status='PENDING', closed_at__isnull=True, closed_by_type__isnull=True,
                      closed_by_user__isnull=True, close_reason_code__isnull=True)
                    | Q(status='CONFIRMED', closed_at__isnull=False, closed_by_type='PASSENGER',
                        closed_by_user__isnull=False, close_reason_code__isnull=True)
                    | Q(status='WITHDRAWN', closed_at__isnull=False, closed_by_type='DRIVER',
                        closed_by_user__isnull=False, close_reason_code__isnull=True)
                    | Q(status='SYSTEM_CLOSED', closed_at__isnull=False, closed_by_type='SYSTEM',
                        closed_by_user__isnull=True, close_reason_code='RIDE_STATE_CHANGED')
                ),
                name='ck_ecp_closure',
            ),
            models.UniqueConstraint(
                fields=['ride_request_id'], condition=Q(status='PENDING'), name='uq_ecp_pending_ride',
            ),
        ]


class EmergencyCompletionProposalAction(models.Model):
    class ActionType(models.TextChoices):
        PROPOSED = 'PROPOSED'
        PASSENGER_CONFIRMED = 'PASSENGER_CONFIRMED'
        DRIVER_WITHDREW = 'DRIVER_WITHDREW'
        SYSTEM_CLOSED = 'SYSTEM_CLOSED'

    class ActorType(models.TextChoices):
        DRIVER = 'DRIVER'
        PASSENGER = 'PASSENGER'
        SYSTEM = 'SYSTEM'

    proposal = models.ForeignKey(
        EmergencyCompletionProposal, on_delete=models.PROTECT,
        db_column='proposal_id', related_name='actions',
    )
    action_sequence = models.BigIntegerField()
    action_type = models.CharField(max_length=20, choices=ActionType.choices)
    actor_type = models.CharField(max_length=9, choices=ActorType.choices)
    actor_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        db_column='actor_user_id', related_name='emergency_completion_proposal_actions',
    )
    reason_code = models.CharField(max_length=32, null=True, blank=True)
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = 'emergency_completion_proposal_action'
        constraints = [
            models.UniqueConstraint(
                fields=['proposal', 'action_sequence'], name='uq_ecpa_proposal_sequence',
            ),
            models.UniqueConstraint(
                fields=['proposal'], condition=Q(action_type='PROPOSED'),
                name='uq_ecpa_proposed_action',
            ),
            models.UniqueConstraint(
                fields=['proposal'],
                condition=Q(action_type__in=['PASSENGER_CONFIRMED', 'DRIVER_WITHDREW', 'SYSTEM_CLOSED']),
                name='uq_ecpa_terminal_action',
            ),
            models.CheckConstraint(condition=Q(action_sequence__gte=1), name='ck_ecpa_sequence'),
            models.CheckConstraint(
                condition=(
                    Q(action_type='PROPOSED', action_sequence=1, actor_type='DRIVER', actor_user__isnull=False,
                      reason_code__isnull=True)
                    | Q(action_type='PASSENGER_CONFIRMED', action_sequence=2, actor_type='PASSENGER',
                        actor_user__isnull=False, reason_code__isnull=True)
                    | Q(action_type='DRIVER_WITHDREW', action_sequence=2, actor_type='DRIVER',
                        actor_user__isnull=False, reason_code__isnull=True)
                    | Q(action_type='SYSTEM_CLOSED', action_sequence=2, actor_type='SYSTEM',
                        actor_user__isnull=True, reason_code='RIDE_STATE_CHANGED')
                ),
                name='ck_ecpa_actor_action',
            ),
        ]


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
