from django.contrib import admin

from admin_utils import ReadOnlyAdmin

from .models import Notification


@admin.register(Notification)
class NotificationAdmin(ReadOnlyAdmin):
    list_display = ('id', 'type', 'pool_id', 'ride_request_id', 'created_at', 'read_at')
    list_filter = ('type', 'read_at')
    search_fields = ('id', 'pool_id', 'ride_request_id')
    ordering = ('-created_at',)
    fields = ('id', 'type', 'pool_id', 'ride_request_id', 'created_at', 'read_at')
    readonly_fields = fields
