from django.contrib import admin

from admin_utils import ReadOnlyAdmin

from .models import DriverProfile, UserAccount


@admin.register(UserAccount)
class UserAccountAdmin(ReadOnlyAdmin):
    list_display = ('id', 'role', 'status', 'is_active', 'is_staff', 'created_at')
    list_filter = ('role', 'status', 'is_active', 'is_staff')
    search_fields = ('id',)
    ordering = ('id',)
    fields = (
        'id', 'role', 'status', 'is_active', 'is_staff', 'is_superuser',
        'created_at', 'updated_at',
    )
    readonly_fields = fields


@admin.register(DriverProfile)
class DriverProfileAdmin(ReadOnlyAdmin):
    list_display = ('account_id', 'is_online', 'online_changed_at')
    list_filter = ('is_online',)
    search_fields = ('user_id',)
    ordering = ('user_id',)
    fields = ('account_id', 'is_online', 'online_changed_at')
    readonly_fields = fields

    @admin.display(description='Account ID', ordering='user_id')
    def account_id(self, obj):
        return obj.user_id
