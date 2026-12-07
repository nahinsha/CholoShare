from django.contrib import admin


class ReadOnlyAdmin(admin.ModelAdmin):
    """Base admin for safely inspecting operational records without mutations."""

    actions = None

    def has_module_permission(self, request):
        """Keep project model sections visible to active superusers."""
        return bool(request.user.is_active and request.user.is_superuser)

    def has_view_permission(self, request, obj=None):
        """Grant read access explicitly; change permission is intentionally denied."""
        return bool(request.user.is_active and request.user.is_superuser)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        return {}
