from django.contrib import admin

from .forms import UserAccountChangeForm, UserAccountCreationForm
from .models import UserAccount


@admin.register(UserAccount)
class UserAccountAdmin(admin.ModelAdmin):
    form = UserAccountChangeForm
    add_form = UserAccountCreationForm
    list_display = ('phone', 'full_name', 'role', 'status', 'is_active', 'is_staff')
    list_filter = ('role', 'status', 'is_active', 'is_staff')
    search_fields = ('phone', 'full_name')
    ordering = ('id',)
    readonly_fields = ('last_login', 'created_at', 'updated_at')

    fieldsets = (
        (None, {'fields': ('phone', 'password')}),
        ('Profile', {'fields': ('full_name', 'gender', 'role', 'phone_verified_at')}),
        ('Account state', {'fields': ('status', 'suspended_at', 'deletion_requested_at', 'grace_started_at', 'anonymized_at', 'token_version')}),
        ('Permissions', {'fields': ('is_active', 'is_staff', 'is_superuser')}),
        ('Login state', {'fields': ('failed_login_count', 'login_locked_until')}),
        ('Timestamps', {'fields': ('last_login', 'created_at', 'updated_at')}),
    )
    add_fieldsets = (
        (None, {'classes': ('wide',), 'fields': ('phone', 'full_name', 'role', 'gender', 'password1', 'password2')}),
    )

    def get_form(self, request, obj=None, **kwargs):
        kwargs['form'] = self.form if obj else self.add_form
        return super().get_form(request, obj, **kwargs)
