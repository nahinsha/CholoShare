from django.contrib import admin

from admin_utils import ReadOnlyAdmin

from .models import Vehicle


@admin.register(Vehicle)
class VehicleAdmin(ReadOnlyAdmin):
    list_display = ('id', 'driver_account_id', 'vehicle_type', 'model_name', 'capacity', 'status')
    list_filter = ('vehicle_type', 'ac_type', 'status')
    search_fields = ('id', 'driver_id', 'model_name')
    ordering = ('id',)
    fields = (
        'id', 'driver_account_id', 'vehicle_type', 'model_name', 'ac_type',
        'capacity', 'status', 'status_changed_at', 'created_at', 'updated_at',
    )
    readonly_fields = fields

    @admin.display(description='Driver account ID', ordering='driver_id')
    def driver_account_id(self, obj):
        return obj.driver_id
