from django.contrib import admin

from admin_utils import ReadOnlyAdmin

from .models import (
    DriverComplaint,
    EmergencyCompletionProposal,
    EmergencyCompletionProposalAction,
    EmergencyReport,
)


@admin.register(EmergencyReport)
class EmergencyReportAdmin(ReadOnlyAdmin):
    list_display = ('id', 'pool_id', 'category', 'resolved_at', 'created_at')
    list_filter = ('category', 'resolved_at')
    search_fields = ('id', 'pool_id')
    ordering = ('-created_at',)
    fields = ('id', 'pool_id', 'category', 'created_at', 'resolved_at')
    readonly_fields = fields


@admin.register(EmergencyCompletionProposal)
class EmergencyCompletionProposalAdmin(ReadOnlyAdmin):
    list_display = ('id', 'pool_id', 'ride_request_id', 'status', 'closed_by_type', 'proposed_at')
    list_filter = ('status', 'closed_by_type')
    search_fields = ('id', 'pool_id', 'ride_request_id')
    ordering = ('-proposed_at',)
    fields = (
        'id', 'pool_id', 'ride_request_id', 'status', 'proposed_at', 'closed_at',
        'closed_by_type', 'close_reason_code',
    )
    readonly_fields = fields


@admin.register(EmergencyCompletionProposalAction)
class EmergencyCompletionProposalActionAdmin(ReadOnlyAdmin):
    list_display = ('id', 'proposal_id', 'action_sequence', 'action_type', 'actor_type', 'created_at')
    list_filter = ('action_type', 'actor_type')
    search_fields = ('id', 'proposal_id')
    ordering = ('-created_at',)
    fields = (
        'id', 'proposal_id', 'action_sequence', 'action_type', 'actor_type',
        'reason_code', 'created_at',
    )
    readonly_fields = fields


@admin.register(DriverComplaint)
class DriverComplaintAdmin(ReadOnlyAdmin):
    list_display = ('id', 'category', 'status', 'decision', 'created_at', 'decided_at')
    list_filter = ('category', 'status', 'decision')
    search_fields = ('id', 'ride_request_id', 'pool_id')
    ordering = ('-created_at',)
    fields = ('id', 'category', 'status', 'decision', 'created_at', 'decided_at')
    readonly_fields = fields
