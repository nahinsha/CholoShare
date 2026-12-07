from django.contrib import admin

from admin_utils import ReadOnlyAdmin

from .models import AdminAuditLog, SecurityEvent


@admin.register(AdminAuditLog)
class AdminAuditLogAdmin(ReadOnlyAdmin):
    list_display = ('id', 'action', 'target_type', 'target_id', 'created_at')
    list_filter = ('action', 'target_type')
    search_fields = ('id', 'target_id')
    ordering = ('-created_at',)
    fields = ('id', 'action', 'target_type', 'target_id', 'created_at')
    readonly_fields = fields


@admin.register(SecurityEvent)
class SecurityEventAdmin(ReadOnlyAdmin):
    list_display = ('id', 'endpoint', 'method', 'event_type', 'status_code', 'attempt_count', 'last_seen_at')
    list_filter = ('method', 'event_type', 'status_code')
    search_fields = ('id', 'endpoint')
    ordering = ('-last_seen_at',)
    fields = (
        'id', 'endpoint', 'method', 'event_type', 'status_code', 'minute_bucket',
        'attempt_count', 'unauthenticated_count', 'admin_denied_count', 'other_count',
        'first_seen_at', 'last_seen_at',
    )
    readonly_fields = fields
