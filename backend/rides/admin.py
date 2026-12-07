from django.contrib import admin

from admin_utils import ReadOnlyAdmin

from .models import Pool, PoolMembership, RideRequest, RideStatusHistory, ServiceArea


@admin.register(RideRequest)
class RideRequestAdmin(ReadOnlyAdmin):
    list_display = ('id', 'passenger_account_id', 'status', 'seats', 'distance_m', 'requested_at')
    list_filter = ('status', 'vehicle_preference', 'ac_preference', 'pool_preference')
    search_fields = ('id', 'passenger_id')
    ordering = ('-requested_at',)
    fields = (
        'id', 'passenger_account_id', 'status', 'seats', 'pickup_zone',
        'destination_zone', 'distance_m', 'route_duration_s', 'vehicle_preference',
        'ac_preference', 'pool_preference', 'requested_at', 'queued_at',
        'interrupted_at', 'ended_at', 'completion_flagged_at',
        'completion_flag_code', 'locations_cleared_at', 'updated_at',
    )
    readonly_fields = fields

    @admin.display(description='Passenger account ID', ordering='passenger_id')
    def passenger_account_id(self, obj):
        return obj.passenger_id


@admin.register(Pool)
class PoolAdmin(ReadOnlyAdmin):
    list_display = ('id', 'driver_id', 'vehicle_id', 'status', 'seats_taken', 'capacity_snapshot', 'created_at')
    list_filter = ('status', 'closed_by_type', 'female_only')
    search_fields = ('id', 'driver_id', 'vehicle_id')
    ordering = ('-created_at',)
    fields = (
        'id', 'driver_id', 'vehicle_id', 'status', 'capacity_snapshot', 'seats_taken',
        'female_only', 'route_distance_m', 'closed_at', 'closed_by_type',
        'created_at', 'updated_at',
    )
    readonly_fields = fields


@admin.register(PoolMembership)
class PoolMembershipAdmin(ReadOnlyAdmin):
    list_display = ('id', 'pool_id', 'ride_request_id', 'seats', 'payment_status', 'final_poisha', 'joined_at')
    list_filter = ('payment_status', 'close_reason')
    search_fields = ('id', 'pool_id', 'ride_request_id')
    ordering = ('-joined_at',)
    fields = (
        'id', 'pool_id', 'ride_request_id', 'seats', 'joined_at', 'closed_at',
        'close_reason', 'subtotal_poisha', 'discount_poisha', 'final_poisha',
        'payment_status', 'paid_at', 'paid_by_driver_id',
    )
    readonly_fields = fields


@admin.register(RideStatusHistory)
class RideStatusHistoryAdmin(ReadOnlyAdmin):
    list_display = ('id', 'ride_id', 'pool_id', 'from_status', 'to_status', 'actor_type', 'created_at')
    list_filter = ('actor_type', 'to_status')
    search_fields = ('id', 'ride_request_id', 'pool_id')
    ordering = ('-created_at',)
    fields = (
        'id', 'ride_id', 'pool_id', 'from_status', 'to_status', 'actor_type',
        'transaction_id', 'created_at',
    )
    readonly_fields = fields

    @admin.display(description='Ride ID', ordering='ride_request_id')
    def ride_id(self, obj):
        return obj.ride_request_id

    @admin.display(description='Transaction ID', ordering='txid')
    def transaction_id(self, obj):
        return obj.txid


@admin.register(ServiceArea)
class ServiceAreaAdmin(ReadOnlyAdmin):
    list_display = ('id', 'version', 'updated_by_account_id', 'updated_at')
    search_fields = ('id', 'version', 'updated_by_id')
    ordering = ('id',)
    fields = ('id', 'geometry', 'version', 'updated_by_account_id', 'updated_at')
    readonly_fields = fields

    @admin.display(description='Updated by account ID', ordering='updated_by_id')
    def updated_by_account_id(self, obj):
        return obj.updated_by_id
