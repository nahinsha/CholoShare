from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Now


ACTIVE_RIDE_STATUSES = ['REQUESTED', 'MATCHED', 'ACCEPTED', 'DRIVER_ARRIVED', 'STARTED', 'INTERRUPTED']
NON_TERMINAL_POOL_STATUSES = ['OPEN', 'ACCEPTED', 'DRIVER_ARRIVED', 'STARTED', 'INTERRUPTED']
TERMINAL_POOL_STATUSES = ['UNASSIGNED', 'CANCELLED', 'COMPLETED']


class RideRequest(models.Model):
    class Status(models.TextChoices):
        REQUESTED = 'REQUESTED'
        MATCHED = 'MATCHED'
        ACCEPTED = 'ACCEPTED'
        DRIVER_ARRIVED = 'DRIVER_ARRIVED'
        STARTED = 'STARTED'
        INTERRUPTED = 'INTERRUPTED'
        COMPLETED = 'COMPLETED'
        CANCELLED = 'CANCELLED'

    passenger = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    status = models.CharField(max_length=15, choices=Status.choices)
    seats = models.SmallIntegerField()
    pickup_zone = models.SmallIntegerField(null=True, blank=True)
    destination_zone = models.SmallIntegerField(null=True, blank=True)
    pickup_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    pickup_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    dest_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    dest_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    pickup_address = models.CharField(max_length=255, null=True, blank=True)
    destination_address = models.CharField(max_length=255, null=True, blank=True)
    locations_cleared_at = models.DateTimeField(null=True, blank=True)
    distance_m = models.IntegerField()
    route_duration_s = models.IntegerField(null=True, blank=True)
    route_geometry = models.JSONField(null=True, blank=True)
    vehicle_preference = models.CharField(max_length=11)
    ac_preference = models.CharField(max_length=14)
    pool_preference = models.CharField(max_length=11, default='ANY')
    payment_method = models.CharField(max_length=5)
    payment_method_updated_at = models.DateTimeField(db_default=Now())
    share_phone = models.BooleanField(default=False)
    requested_at = models.DateTimeField(db_default=Now())
    queued_at = models.DateTimeField(db_default=Now())
    interrupted_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    completion_flagged_at = models.DateTimeField(null=True, blank=True)
    completion_flag_code = models.CharField(max_length=40, null=True, blank=True)
    updated_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = 'ride_request'
        indexes = [models.Index(fields=['passenger', 'status'], name='ix_ride_passenger_status')]
        constraints = [
            models.UniqueConstraint(fields=['id', 'passenger'], name='uq_ride_id_passenger'),
            models.UniqueConstraint(fields=['passenger'], condition=Q(status__in=ACTIVE_RIDE_STATUSES), name='uq_ride_active_passenger'),
            models.CheckConstraint(condition=Q(status__in=['REQUESTED', 'MATCHED', 'ACCEPTED', 'DRIVER_ARRIVED', 'STARTED', 'INTERRUPTED', 'COMPLETED', 'CANCELLED']), name='ck_r_status'),
            models.CheckConstraint(condition=Q(seats__gte=1, seats__lte=3), name='ck_r_seats'),
            models.CheckConstraint(condition=Q(distance_m__gt=0), name='ck_r_distance'),
            models.CheckConstraint(condition=Q(vehicle_preference__in=['ANY', 'PRIVATE_CAR', 'CNG', 'LEGUNA', 'BIKE', 'RICKSHAW']), name='ck_r_vehicle_pref'),
            models.CheckConstraint(condition=Q(ac_preference__in=['ANY', 'AC', 'NON_AC', 'NOT_APPLICABLE']), name='ck_r_ac_pref'),
            models.CheckConstraint(
                condition=(Q(vehicle_preference='PRIVATE_CAR', ac_preference__in=['ANY', 'AC', 'NON_AC'])
                           | (~Q(vehicle_preference='PRIVATE_CAR') & Q(ac_preference='NOT_APPLICABLE'))),
                name='ck_r1_ac_consistency',
            ),
            models.CheckConstraint(condition=Q(pool_preference__in=['ANY', 'FEMALE_ONLY']), name='ck_r_pool_pref'),
            models.CheckConstraint(condition=Q(payment_method__in=['CASH', 'BKASH', 'NAGAD']), name='ck_r_payment_method'),
            models.CheckConstraint(condition=Q(queued_at__gte=F('requested_at')), name='ck_r_queued_at'),
            models.CheckConstraint(
                condition=(Q(locations_cleared_at__isnull=True,
                             pickup_lat__isnull=False, pickup_lng__isnull=False, dest_lat__isnull=False, dest_lng__isnull=False)
                           | Q(locations_cleared_at__isnull=False,
                               pickup_lat__isnull=True, pickup_lng__isnull=True, dest_lat__isnull=True, dest_lng__isnull=True,
                               pickup_address__isnull=True, destination_address__isnull=True, ended_at__isnull=False)),
                name='ck_r2_location_presence',
            ),
            models.CheckConstraint(condition=Q(pickup_lat__isnull=True) | Q(pickup_lat__gte=-90, pickup_lat__lte=90), name='ck_r_pickup_lat'),
            models.CheckConstraint(condition=Q(dest_lat__isnull=True) | Q(dest_lat__gte=-90, dest_lat__lte=90), name='ck_r_dest_lat'),
            models.CheckConstraint(condition=Q(pickup_lng__isnull=True) | Q(pickup_lng__gte=-180, pickup_lng__lte=180), name='ck_r_pickup_lng'),
            models.CheckConstraint(condition=Q(dest_lng__isnull=True) | Q(dest_lng__gte=-180, dest_lng__lte=180), name='ck_r_dest_lng'),
            models.CheckConstraint(
                condition=(Q(pickup_zone__isnull=True, destination_zone__isnull=True)
                           | (Q(pickup_zone__isnull=False, destination_zone__isnull=False,
                                pickup_zone__gte=0, pickup_zone__lte=2,
                                destination_zone__gte=0, destination_zone__lte=2)
                              & ~Q(pickup_zone=F('destination_zone')))),
                name='ck_r4_zones',
            ),
            models.CheckConstraint(
                condition=(Q(status__in=['COMPLETED', 'CANCELLED'], ended_at__isnull=False)
                           | (~Q(status__in=['COMPLETED', 'CANCELLED']) & Q(ended_at__isnull=True))),
                name='ck_r5_ended_at',
            ),
            models.CheckConstraint(
                condition=(Q(status='INTERRUPTED', interrupted_at__isnull=False)
                           | (~Q(status='INTERRUPTED') & Q(interrupted_at__isnull=True))),
                name='ck_r5_interrupted_at',
            ),
            models.CheckConstraint(
                condition=((Q(completion_flagged_at__isnull=True) & Q(completion_flag_code__isnull=True))
                           | (Q(completion_flagged_at__isnull=False, completion_flag_code__isnull=False, status='COMPLETED'))),
                name='ck_r6_completion_flag',
            ),
        ]


class Pool(models.Model):
    class Status(models.TextChoices):
        OPEN = 'OPEN'
        ACCEPTED = 'ACCEPTED'
        DRIVER_ARRIVED = 'DRIVER_ARRIVED'
        STARTED = 'STARTED'
        INTERRUPTED = 'INTERRUPTED'
        COMPLETED = 'COMPLETED'
        UNASSIGNED = 'UNASSIGNED'
        CANCELLED = 'CANCELLED'

    class CloserType(models.TextChoices):
        PASSENGER = 'PASSENGER'
        DRIVER = 'DRIVER'
        ADMIN = 'ADMIN'
        SYSTEM = 'SYSTEM'

    vehicle_id = models.BigIntegerField()
    driver_id = models.BigIntegerField()
    status = models.CharField(max_length=15, choices=Status.choices)
    capacity_snapshot = models.SmallIntegerField()
    seats_taken = models.SmallIntegerField(default=0)
    female_only = models.BooleanField(default=False)
    created_at = models.DateTimeField(db_default=Now())
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by_type = models.CharField(max_length=9, choices=CloserType.choices, null=True, blank=True)
    closed_by_user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, db_column='closed_by_user_id', related_name='closed_pools')
    closed_reason = models.CharField(max_length=255, null=True, blank=True)
    updated_at = models.DateTimeField(db_default=Now())
    route_geometry = models.JSONField(null=True, blank=True)
    route_stops = models.JSONField(null=True, blank=True)
    route_distance_m = models.IntegerField(null=True, blank=True)

    class Meta:
        db_table = 'pool'
        constraints = [
            models.UniqueConstraint(fields=['id', 'driver_id'], name='uq_pool_id_driver'),
            models.UniqueConstraint(fields=['vehicle_id'], condition=Q(status__in=NON_TERMINAL_POOL_STATUSES), name='uq_pool_nonterminal_vehicle'),
            models.CheckConstraint(condition=Q(status__in=['OPEN', 'ACCEPTED', 'DRIVER_ARRIVED', 'STARTED', 'INTERRUPTED', 'COMPLETED', 'UNASSIGNED', 'CANCELLED']), name='ck_p_status'),
            models.CheckConstraint(condition=Q(capacity_snapshot__gte=1, capacity_snapshot__lte=14), name='ck_p_capacity'),
            models.CheckConstraint(condition=Q(seats_taken__gte=0) & Q(seats_taken__lte=F('capacity_snapshot')), name='ck_p_seats'),
            models.CheckConstraint(
                condition=(Q(status__in=TERMINAL_POOL_STATUSES, closed_at__isnull=False, seats_taken=0)
                           | (~Q(status__in=TERMINAL_POOL_STATUSES) & Q(closed_at__isnull=True, closed_by_type__isnull=True, closed_by_user__isnull=True, closed_reason__isnull=True))),
                name='ck_p1_terminal_closure',
            ),
            models.CheckConstraint(
                condition=(~Q(status__in=['UNASSIGNED', 'CANCELLED']) | Q(closed_by_type__isnull=False))
                & (~Q(status='UNASSIGNED') | (Q(closed_reason__isnull=False) & ~Q(closed_reason__regex=r'^\s*$'))),
                name='ck_p2_closer_reason',
            ),
            models.CheckConstraint(
                condition=(Q(closed_by_type='SYSTEM', closed_by_user__isnull=True)
                           | (Q(closed_by_type__in=['PASSENGER', 'DRIVER', 'ADMIN'], closed_by_user__isnull=False))
                           | (Q(closed_by_type__isnull=True, closed_by_user__isnull=True))),
                name='ck_p3_actor_consistency',
            ),
        ]


class PoolMembership(models.Model):
    class CloseReason(models.TextChoices):
        UNASSIGNED = 'UNASSIGNED'
        CANCELLED = 'CANCELLED'
        COMPLETED = 'COMPLETED'

    pool = models.ForeignKey(Pool, on_delete=models.PROTECT)
    ride_request = models.ForeignKey(RideRequest, on_delete=models.PROTECT)
    seats = models.SmallIntegerField()
    joined_at = models.DateTimeField(db_default=Now())
    closed_at = models.DateTimeField(null=True, blank=True)
    close_reason = models.CharField(max_length=10, choices=CloseReason.choices, null=True, blank=True)
    subtotal_poisha = models.IntegerField()
    discount_poisha = models.IntegerField()
    final_poisha = models.IntegerField()
    payment_status = models.CharField(max_length=6, default='UNPAID')
    paid_at = models.DateTimeField(null=True, blank=True)
    paid_by_driver_id = models.BigIntegerField(null=True, blank=True)

    class Meta:
        db_table = 'pool_membership'
        indexes = [models.Index(fields=['pool'], condition=Q(closed_at__isnull=True), name='ix_membership_active_pool'),
                   models.Index(fields=['ride_request', 'pool'], name='ix_membership_ride_pool')]
        constraints = [
            models.UniqueConstraint(fields=['pool', 'ride_request'], name='uq_membership_pool_ride'),
            models.UniqueConstraint(fields=['ride_request'], condition=Q(closed_at__isnull=True), name='uq_membership_active_ride'),
            models.CheckConstraint(condition=Q(seats__gte=1, seats__lte=3), name='ck_m_seats'),
            models.CheckConstraint(condition=Q(close_reason__in=['UNASSIGNED', 'CANCELLED', 'COMPLETED']) | Q(close_reason__isnull=True), name='ck_m_close_reason'),
            models.CheckConstraint(condition=(Q(closed_at__isnull=True, close_reason__isnull=True) | Q(closed_at__isnull=False, close_reason__isnull=False)), name='ck_m4_close_pair'),
            models.CheckConstraint(condition=Q(subtotal_poisha__gte=0) & Q(discount_poisha__gte=0) & Q(final_poisha__gte=0), name='ck_m_nonnegative_fare'),
            models.CheckConstraint(condition=Q(final_poisha=F('subtotal_poisha') - F('discount_poisha')), name='ck_m1_fare_arithmetic'),
            models.CheckConstraint(condition=Q(discount_poisha=0) | Q(discount_poisha=F('subtotal_poisha') * 20 / 100), name='ck_m2_discount'),
            models.CheckConstraint(condition=Q(payment_status__in=['UNPAID', 'PAID']), name='ck_m_payment_status'),
            models.CheckConstraint(
                condition=(Q(payment_status='PAID', paid_at__isnull=False, paid_by_driver_id__isnull=False)
                           | Q(payment_status='UNPAID', paid_at__isnull=True, paid_by_driver_id__isnull=True)),
                name='ck_m3_payment_consistency',
            ),
        ]


class RideStatusHistory(models.Model):
    class ActorType(models.TextChoices):
        PASSENGER = 'PASSENGER'
        DRIVER = 'DRIVER'
        ADMIN = 'ADMIN'
        SYSTEM = 'SYSTEM'

    ride_request = models.ForeignKey(RideRequest, on_delete=models.PROTECT)
    pool = models.ForeignKey(Pool, null=True, blank=True, on_delete=models.PROTECT)
    from_status = models.CharField(max_length=15, null=True, blank=True)
    to_status = models.CharField(max_length=15)
    actor_type = models.CharField(max_length=9, choices=ActorType.choices)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, db_column='changed_by_id', related_name='ride_status_changes')
    reason = models.CharField(max_length=255, null=True, blank=True)
    txid = models.BigIntegerField(db_default=models.Func(function='txid_current'))
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = 'ride_status_history'
        indexes = [models.Index(fields=['ride_request', 'created_at'], name='ix_history_ride_created'),
                   models.Index(fields=['txid'], name='ix_history_txid')]
        constraints = [
            models.CheckConstraint(condition=Q(actor_type__in=['PASSENGER', 'DRIVER', 'ADMIN', 'SYSTEM']), name='ck_h_actor_type'),
            models.CheckConstraint(condition=(Q(actor_type='SYSTEM', changed_by__isnull=True) | (~Q(actor_type='SYSTEM') & Q(changed_by__isnull=False))), name='ck_h1_actor'),
            models.CheckConstraint(condition=(Q(from_status__isnull=True, to_status='REQUESTED')
                | Q(from_status='REQUESTED', to_status='MATCHED')
                | Q(from_status='MATCHED', to_status='ACCEPTED')
                | Q(from_status='ACCEPTED', to_status='DRIVER_ARRIVED')
                | Q(from_status='DRIVER_ARRIVED', to_status='STARTED')
                | Q(from_status='STARTED', to_status__in=['COMPLETED', 'INTERRUPTED'])
                | Q(from_status='INTERRUPTED', to_status__in=['STARTED', 'COMPLETED', 'CANCELLED'])
                | Q(from_status__in=['MATCHED', 'ACCEPTED', 'DRIVER_ARRIVED'], to_status='REQUESTED')
                | Q(from_status__in=['REQUESTED', 'MATCHED', 'ACCEPTED', 'DRIVER_ARRIVED'], to_status='CANCELLED')
                | Q(from_status='STARTED', to_status='CANCELLED')), name='ck_h2_transition'),
            models.CheckConstraint(condition=(Q(from_status__isnull=True, to_status='REQUESTED')
                | Q(from_status__isnull=False, to_status='REQUESTED', reason__isnull=False)
                | Q(from_status__isnull=False, to_status='INTERRUPTED', reason__isnull=False)
                | Q(to_status='CANCELLED', reason__isnull=False)
                | (~Q(to_status='REQUESTED') & ~Q(to_status='INTERRUPTED') & ~Q(to_status='CANCELLED')))
                & (Q(reason__isnull=True) | ~Q(reason__regex=r'^\s*$')), name='ck_h3_reason'),
            models.CheckConstraint(condition=~Q(to_status='CANCELLED') | Q(actor_type__in=['PASSENGER', 'ADMIN', 'SYSTEM']), name='ck_h4_cancel_actor'),
            models.CheckConstraint(condition=~Q(from_status='STARTED', to_status='CANCELLED') | Q(actor_type='ADMIN'), name='ck_h4_started_cancel_admin'),
            models.CheckConstraint(condition=~Q(from_status='INTERRUPTED', to_status='CANCELLED') | Q(actor_type__in=['PASSENGER', 'ADMIN', 'SYSTEM']), name='ck_h4_interrupted_cancel_actor'),
        ]


class ServiceArea(models.Model):
    """The Admin-managed Phase 2 service boundary (one active boundary)."""

    id = models.SmallIntegerField(primary_key=True, default=1, editable=False)
    geometry = models.JSONField()
    version = models.PositiveIntegerField(default=1)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = 'service_area'
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name='ck_service_area_singleton'),
            models.CheckConstraint(condition=Q(version__gte=1), name='ck_service_area_version'),
        ]


class RideLocationSample(models.Model):
    """Precise, short-lived location samples scoped to an assigned ride."""

    ride_request = models.ForeignKey(RideRequest, on_delete=models.PROTECT)
    pool = models.ForeignKey(Pool, on_delete=models.PROTECT)
    driver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    latitude = models.DecimalField(max_digits=8, decimal_places=5)
    longitude = models.DecimalField(max_digits=8, decimal_places=5)
    accuracy_m = models.DecimalField(max_digits=7, decimal_places=2)
    device_sampled_at = models.DateTimeField()
    sequence = models.BigIntegerField()
    received_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = 'ride_location_sample'
        indexes = [
            models.Index(fields=['ride_request', '-received_at'], name='ix_location_ride_received'),
            models.Index(fields=['received_at'], name='ix_location_retention'),
        ]
        constraints = [
            models.UniqueConstraint(fields=['ride_request', 'sequence'], name='uq_location_ride_sequence'),
            models.CheckConstraint(condition=Q(latitude__gte=-90, latitude__lte=90), name='ck_location_lat'),
            models.CheckConstraint(condition=Q(longitude__gte=-180, longitude__lte=180), name='ck_location_lng'),
            models.CheckConstraint(condition=Q(accuracy_m__gt=0, accuracy_m__lte=100), name='ck_location_accuracy'),
            models.CheckConstraint(condition=Q(sequence__gte=1), name='ck_location_sequence'),
        ]
