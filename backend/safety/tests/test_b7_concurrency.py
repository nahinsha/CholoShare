import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from accounts.models import DriverProfile, LoginIpState, OtpChallenge, RateLimitCounter, UserAccount
from adminops.models import AdminAuditLog
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from vehicles.models import Vehicle


class B7PostgreSQLConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def _fixture_teardown(self):
        guarded = [
            ('admin_audit_log', 'trg_t5_audit_truncate'),
            ('ride_status_history', 'trg_t5_history_truncate'),
            ('emergency_completion_proposal', 'trg_ecp_no_truncate'),
            ('emergency_completion_proposal_action', 'trg_ecpa_no_truncate'),
        ]
        with connection.cursor() as cursor:
            for table, trigger in guarded:
                cursor.execute(f'ALTER TABLE {table} DISABLE TRIGGER {trigger}')
        try:
            super()._fixture_teardown()
        finally:
            with connection.cursor() as cursor:
                for table, trigger in guarded:
                    cursor.execute(f'ALTER TABLE {table} ENABLE TRIGGER {trigger}')

    def setUp(self):
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_setting(%s)', ['server_version_num'])
            self.assertTrue(cursor.fetchone()[0].startswith('16'), 'B7 requires PostgreSQL 16')
        self.driver = self.user(101, 'DRIVER', 'MALE')
        DriverProfile = __import__('accounts.models', fromlist=['DriverProfile']).DriverProfile
        DriverProfile.objects.create(user=self.driver)
        self.vehicle = Vehicle.objects.create(
            driver=self.driver, vehicle_type='PRIVATE_CAR', model_name='B7 test vehicle',
            ac_type='AC', capacity=3,
        )
        self.seed_passenger = self.user(102, 'PASSENGER', 'FEMALE')
        self.pool, self.seed_ride, self.seed_membership = self.pool_with_member(
            self.driver, self.vehicle, self.seed_passenger, capacity=2,
        )

    def user(self, suffix, role, gender):
        return UserAccount.objects.create_user(
            phone=f'+88017000{suffix:04d}', full_name=f'B7 {role} {suffix}',
            password='local-only-B7-test-Password-91!', role=role, gender=gender,
        )

    def ride(self, passenger, *, matchable=False):
        route = ({
            'pickup_zone': 1,
            'destination_zone': 2,
        } if matchable else {})
        with transaction.atomic():
            ride = RideRequest.objects.create(
                passenger=passenger, status='REQUESTED', seats=1,
                **route,
                pickup_lat='23.780000', pickup_lng='90.410000',
                dest_lat='23.790000', dest_lng='90.420000',
                pickup_address='B7 pickup', destination_address='B7 destination',
                distance_m=2000, vehicle_preference='PRIVATE_CAR', ac_preference='AC',
                pool_preference='ANY', payment_method='CASH',
            )
            RideStatusHistory.objects.create(
                ride_request=ride, from_status=None, to_status='REQUESTED',
                actor_type='PASSENGER', changed_by=passenger,
            )
        return ride

    def pool_with_member(self, driver, vehicle, passenger, capacity=3):
        ride = self.ride(passenger)
        with transaction.atomic():
            pool = Pool.objects.create(
                vehicle_id=vehicle.pk, driver_id=driver.pk, status='OPEN',
                capacity_snapshot=capacity, seats_taken=1,
            )
            membership = PoolMembership.objects.create(
                pool=pool, ride_request=ride, seats=1,
                subtotal_poisha=6000, discount_poisha=0, final_poisha=6000,
            )
        return pool, ride, membership

    @staticmethod
    def _run_pair(fn_a, fn_b):
        barrier = threading.Barrier(2)
        outcomes = []
        errors = []
        guard = threading.Lock()

        def runner(fn):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                result = fn()
                with guard:
                    outcomes.append(result)
            except BaseException as exc:
                with guard:
                    errors.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=runner, args=(fn,)) for fn in (fn_a, fn_b)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        if any(thread.is_alive() for thread in threads):
            raise AssertionError('concurrency worker hung; possible deadlock')
        if errors:
            raise errors[0]
        return outcomes

    @staticmethod
    def _lock(queryset):
        return queryset.select_for_update(no_key=True, of=('self',)).get()

    def _book_waiting_ride(self, vehicle_id, driver_id, pool_id, ride_id):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '5s'")
                cursor.execute("SET LOCAL statement_timeout = '10s'")
            self._lock(Vehicle.objects.filter(pk=vehicle_id))
            candidate = RideRequest.objects.get(pk=ride_id)
            self._lock(UserAccount.objects.filter(pk=candidate.passenger_id))
            pool = self._lock(Pool.objects.filter(pk=pool_id))
            ride = self._lock(RideRequest.objects.filter(pk=ride_id))
            if pool.status != 'OPEN' or pool.seats_taken + ride.seats > pool.capacity_snapshot:
                return 'NO_SEAT_OR_CLOSED'
            if PoolMembership.objects.filter(ride_request_id=ride.pk, closed_at__isnull=True).exists():
                return 'ALREADY_MEMBER'
            PoolMembership.objects.create(
                pool_id=pool.pk, ride_request_id=ride.pk, seats=ride.seats,
                subtotal_poisha=6000, discount_poisha=0, final_poisha=6000,
            )
            Pool.objects.filter(pk=pool.pk).update(seats_taken=pool.seats_taken + ride.seats)
            RideRequest.objects.filter(pk=ride.pk).update(status='MATCHED')
            RideStatusHistory.objects.create(
                ride_request_id=ride.pk, pool_id=pool.pk, from_status='REQUESTED',
                to_status='MATCHED', actor_type='SYSTEM', changed_by=None,
            )
            return 'BOOKED'

    def test_last_seat_race_has_one_winner_and_no_overbooking(self):
        passengers = [self.user(103, 'PASSENGER', 'FEMALE'), self.user(104, 'PASSENGER', 'MALE')]
        candidates = [self.ride(p) for p in passengers]
        results = self._run_pair(*[
            lambda r=ride: self._book_waiting_ride(self.vehicle.pk, self.driver.pk, self.pool.pk, r.pk)
            for ride in candidates
        ])
        self.assertEqual(results.count('BOOKED'), 1)
        self.pool.refresh_from_db()
        self.assertLessEqual(self.pool.seats_taken, self.pool.capacity_snapshot)
        active = PoolMembership.objects.filter(pool=self.pool, closed_at__isnull=True)
        self.assertEqual(self.pool.seats_taken, sum(m.seats for m in active))
        self.assertEqual(active.count(), 2)

    def test_same_ride_cannot_join_two_pools_concurrently(self):
        other_driver = self.user(105, 'DRIVER', 'MALE')
        other_vehicle = Vehicle.objects.create(
            driver=other_driver, vehicle_type='PRIVATE_CAR', model_name='B7 second vehicle',
            ac_type='AC', capacity=3,
        )
        other_seed = self.user(106, 'PASSENGER', 'FEMALE')
        other_pool, _, _ = self.pool_with_member(other_driver, other_vehicle, other_seed)
        candidate_user = self.user(107, 'PASSENGER', 'MALE')
        candidate = self.ride(candidate_user)
        results = self._run_pair(
            lambda: self._book_waiting_ride(self.vehicle.pk, self.driver.pk, self.pool.pk, candidate.pk),
            lambda: self._book_waiting_ride(other_vehicle.pk, other_driver.pk, other_pool.pk, candidate.pk),
        )
        self.assertEqual(results.count('BOOKED'), 1)
        self.assertEqual(PoolMembership.objects.filter(
            ride_request=candidate, closed_at__isnull=True,
        ).count(), 1)

    def test_booking_races_with_cancellation_without_losing_seat_accounting(self):
        waiting_user = self.user(108, 'PASSENGER', 'FEMALE')
        waiting = self.ride(waiting_user)

        def cancel_seed():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                    cursor.execute("SET LOCAL statement_timeout = '10s'")
                pool = self._lock(Pool.objects.filter(pk=self.pool.pk))
                ride = self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
                stamp = timezone.now()
                RideRequest.objects.filter(pk=ride.pk).update(
                    status='CANCELLED', ended_at=stamp, interrupted_at=None,
                )
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk, pool_id=pool.pk, from_status=ride.status,
                    to_status='CANCELLED', actor_type='PASSENGER',
                    changed_by=self.seed_passenger, reason='Passenger cancellation',
                )
                PoolMembership.objects.filter(pk=self.seed_membership.pk).update(
                    closed_at=stamp, close_reason='CANCELLED',
                )
                remaining = PoolMembership.objects.filter(
                    pool=pool, closed_at__isnull=True,
                ).exclude(ride_request_id=ride.pk).exists()
                if not remaining:
                    Pool.objects.filter(pk=pool.pk).update(
                        status='CANCELLED', closed_at=stamp, closed_by_type='PASSENGER',
                        closed_by_user_id=self.seed_passenger.pk, seats_taken=0,
                    )
                else:
                    Pool.objects.filter(pk=pool.pk).update(seats_taken=pool.seats_taken - ride.seats)
                return 'CANCELLED'

        results = self._run_pair(
            cancel_seed,
            lambda: self._book_waiting_ride(self.vehicle.pk, self.driver.pk, self.pool.pk, waiting.pk),
        )
        self.assertIn('CANCELLED', results)
        self.pool.refresh_from_db()
        active = PoolMembership.objects.filter(pool=self.pool, closed_at__isnull=True)
        self.assertEqual(self.pool.seats_taken, sum(m.seats for m in active))
        self.assertLessEqual(self.pool.seats_taken, self.pool.capacity_snapshot)

    def test_driver_unassign_races_with_passenger_cancellation_without_double_release(self):
        with transaction.atomic():
            RideRequest.objects.filter(pk=self.seed_ride.pk).update(status='MATCHED')
            RideStatusHistory.objects.create(
                ride_request_id=self.seed_ride.pk, pool_id=self.pool.pk,
                from_status='REQUESTED', to_status='MATCHED',
                actor_type='SYSTEM', changed_by=None,
            )

        def unassign():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                pool = self._lock(Pool.objects.filter(pk=self.pool.pk))
                if pool.status != 'OPEN':
                    return 'UNASSIGN_LOST'
                ride = self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
                if ride.status != 'MATCHED':
                    return 'UNASSIGN_LOST'
                stamp = timezone.now()
                Pool.objects.filter(pk=pool.pk).update(
                    status='UNASSIGNED', closed_at=stamp, closed_by_type='DRIVER',
                    closed_by_user_id=self.driver.pk, closed_reason='driver unassign', seats_taken=0,
                )
                PoolMembership.objects.filter(pk=self.seed_membership.pk).update(
                    closed_at=stamp, close_reason='UNASSIGNED',
                )
                RideRequest.objects.filter(pk=ride.pk).update(status='REQUESTED', queued_at=stamp)
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk, pool_id=pool.pk, from_status='MATCHED',
                    to_status='REQUESTED', actor_type='DRIVER', changed_by=self.driver,
                    reason='driver unassign',
                )
                return 'UNASSIGNED'

        def passenger_cancel():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                # The membership is discovered without a lock, then the Pool and
                # Ride are acquired in the approved order and membership rechecked.
                initial = PoolMembership.objects.filter(
                    ride_request_id=self.seed_ride.pk, closed_at__isnull=True,
                ).first()
                if initial:
                    pool = self._lock(Pool.objects.filter(pk=initial.pool_id))
                    ride = self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
                else:
                    pool = None
                    ride = self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
                if ride.status in ('CANCELLED', 'COMPLETED'):
                    return 'CANCEL_LOST'
                active = PoolMembership.objects.filter(
                    ride_request_id=ride.pk, closed_at__isnull=True,
                ).first()
                stamp = timezone.now()
                RideRequest.objects.filter(pk=ride.pk).update(
                    status='CANCELLED', ended_at=stamp, interrupted_at=None,
                )
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk, pool_id=active.pool_id if active else None,
                    from_status=ride.status, to_status='CANCELLED',
                    actor_type='PASSENGER', changed_by=self.seed_passenger,
                    reason='passenger cancellation',
                )
                if active:
                    PoolMembership.objects.filter(pk=active.pk).update(
                        closed_at=stamp, close_reason='CANCELLED',
                    )
                    other_active = PoolMembership.objects.filter(
                        pool_id=pool.pk, closed_at__isnull=True,
                    ).exclude(pk=active.pk).exists()
                    if other_active:
                        Pool.objects.filter(pk=pool.pk).update(seats_taken=pool.seats_taken - active.seats)
                    elif pool.status not in ('UNASSIGNED', 'CANCELLED', 'COMPLETED'):
                        Pool.objects.filter(pk=pool.pk).update(
                            status='CANCELLED', closed_at=stamp, closed_by_type='PASSENGER',
                            closed_by_user_id=self.seed_passenger.pk, seats_taken=0,
                        )
                return 'CANCELLED'

        outcomes = self._run_pair(unassign, passenger_cancel)
        self.assertIn('CANCELLED', outcomes)
        self.seed_ride.refresh_from_db()
        self.pool.refresh_from_db()
        self.assertEqual(self.seed_ride.status, 'CANCELLED')
        self.assertFalse(PoolMembership.objects.filter(
            ride_request=self.seed_ride, closed_at__isnull=True,
        ).exists())
        self.assertEqual(self.pool.seats_taken, 0)

    def test_phone_change_races_with_ride_creation_under_user_lock(self):
        passenger = self.user(112, 'PASSENGER', 'FEMALE')
        UserAccount.objects.filter(pk=passenger.pk).update(phone_verified_at=timezone.now())
        requested_phone = '+8801700099999'
        def change_phone():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                user = self._lock(UserAccount.objects.filter(pk=passenger.pk))
                if RideRequest.objects.filter(
                    passenger_id=user.pk,
                    status__in=['REQUESTED','MATCHED','ACCEPTED','DRIVER_ARRIVED','STARTED','INTERRUPTED'],
                ).exists():
                    return 'PHONE_BLOCKED_BY_RIDE'
                UserAccount.objects.filter(pk=user.pk).update(phone=requested_phone)
                return 'PHONE_CHANGED'

        def create_ride():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                user = self._lock(UserAccount.objects.filter(pk=passenger.pk))
                if not user.phone_verified_at or user.status != 'ACTIVE' or user.suspended_at:
                    return 'RIDE_REJECTED'
                request = RideRequest.objects.create(
                    passenger_id=user.pk, status='REQUESTED', seats=1,
                    pickup_lat='23.780000', pickup_lng='90.410000',
                    dest_lat='23.790000', dest_lng='90.420000', distance_m=2000,
                    vehicle_preference='ANY', ac_preference='NOT_APPLICABLE', payment_method='CASH',
                )
                RideStatusHistory.objects.create(
                    ride_request_id=request.pk, from_status=None, to_status='REQUESTED',
                    actor_type='PASSENGER', changed_by=user,
                )
                return 'RIDE_CREATED'

        outcomes = self._run_pair(change_phone, create_ride)
        passenger.refresh_from_db()
        created = RideRequest.objects.filter(passenger=passenger).exists()
        self.assertTrue(created)
        self.assertIn('RIDE_CREATED', outcomes)
        if 'PHONE_CHANGED' in outcomes:
            # Phone change serialized first; the later ride creation is allowed.
            self.assertEqual(passenger.phone, requested_phone)
            self.assertNotIn('PHONE_BLOCKED_BY_RIDE', outcomes)
        else:
            # Ride creation serialized first, so the active ride blocks phone change.
            self.assertIn('PHONE_BLOCKED_BY_RIDE', outcomes)
            self.assertEqual(passenger.phone, '+880170000112')

    def test_vehicle_suspension_races_with_pool_creation_in_global_lock_order(self):
        driver = self.user(113, 'DRIVER', 'MALE')
        UserAccount.objects.filter(pk=driver.pk).update(phone_verified_at=timezone.now())
        profile = DriverProfile.objects.create(user=driver, is_online=True)
        vehicle = Vehicle.objects.create(
            driver=driver, vehicle_type='PRIVATE_CAR', model_name='B7 suspension vehicle',
            ac_type='AC', capacity=3,
        )
        passenger = self.user(114, 'PASSENGER', 'FEMALE')
        UserAccount.objects.filter(pk=passenger.pk).update(phone_verified_at=timezone.now())
        self.ride(passenger)
        waiting = RideRequest.objects.get(passenger=passenger)
        admin = UserAccount.objects.create_superuser(
            phone='+8801700099111', full_name='B7 Admin', password='local-only-B7-test-Password-91!',
        )
        DriverProfile.objects.filter(pk=driver.pk).update(is_online=True)

        def match_once():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                    cursor.execute("SET LOCAL statement_timeout = '10s'")
                locked_vehicle = self._lock(Vehicle.objects.filter(pk=vehicle.pk))
                users = list(UserAccount.objects.filter(pk__in=[driver.pk, passenger.pk]).order_by('pk'))
                for user in users:
                    self._lock(UserAccount.objects.filter(pk=user.pk))
                waiting_row = self._lock(RideRequest.objects.filter(pk=waiting.pk))
                if (locked_vehicle.status != 'ACTIVE'
                        or not DriverProfile.objects.filter(user_id=driver.pk, is_online=True).exists()):
                    return 'INELIGIBLE'
                if Pool.objects.filter(vehicle_id=vehicle.pk, status__in=[
                    'OPEN','ACCEPTED','DRIVER_ARRIVED','STARTED','INTERRUPTED',
                ]).exists():
                    return 'POOL_ALREADY_EXISTS'
                pool = Pool.objects.create(
                    vehicle_id=vehicle.pk, driver_id=driver.pk, status='OPEN',
                    capacity_snapshot=vehicle.capacity, seats_taken=waiting_row.seats,
                )
                PoolMembership.objects.create(
                    pool=pool, ride_request=waiting_row, seats=waiting_row.seats,
                    subtotal_poisha=6000, discount_poisha=0, final_poisha=6000,
                )
                RideRequest.objects.filter(pk=waiting_row.pk).update(status='MATCHED')
                RideStatusHistory.objects.create(
                    ride_request_id=waiting_row.pk, pool_id=pool.pk,
                    from_status='REQUESTED', to_status='MATCHED',
                    actor_type='SYSTEM', changed_by=None,
                )
                from notifications.models import Notification
                Notification.objects.create(
                    recipient_id=driver.pk, type='DRIVER_POOL_ASSIGNED', pool_id=pool.pk,
                )
                return 'POOL_CREATED'

        def suspend_vehicle():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                    cursor.execute("SET LOCAL statement_timeout = '10s'")
                self._lock(Vehicle.objects.filter(pk=vehicle.pk))
                pools = list(Pool.objects.filter(
                    vehicle_id=vehicle.pk,
                    status__in=['OPEN','ACCEPTED','DRIVER_ARRIVED'],
                ).order_by('pk'))
                for item in pools:
                    item = self._lock(Pool.objects.filter(pk=item.pk))
                    rides = list(RideRequest.objects.filter(
                        poolmembership__pool_id=item.pk, poolmembership__closed_at__isnull=True,
                    ).order_by('pk'))
                    for ride in rides:
                        ride = self._lock(RideRequest.objects.filter(pk=ride.pk))
                        stamp = timezone.now()
                        Pool.objects.filter(pk=item.pk).update(
                            status='UNASSIGNED', closed_at=stamp, closed_by_type='ADMIN',
                            closed_by_user_id=admin.pk, closed_reason='vehicle suspended', seats_taken=0,
                        )
                        PoolMembership.objects.filter(
                            pool_id=item.pk, ride_request_id=ride.pk, closed_at__isnull=True,
                        ).update(closed_at=stamp, close_reason='UNASSIGNED')
                        RideRequest.objects.filter(pk=ride.pk).update(status='REQUESTED', queued_at=stamp)
                        RideStatusHistory.objects.create(
                            ride_request_id=ride.pk, pool_id=item.pk,
                            from_status=ride.status, to_status='REQUESTED', actor_type='ADMIN',
                            changed_by=admin, reason='vehicle suspended',
                        )
                Vehicle.objects.filter(pk=vehicle.pk).update(status='SUSPENDED')
                DriverProfile.objects.filter(pk=driver.pk).update(is_online=False)
                AdminAuditLog.objects.create(
                    admin=admin, action='VEHICLE_SUSPEND', target_type='VEHICLE',
                    target_id=vehicle.pk, reason='B7 concurrency verification',
                    metadata={'previous_status':'ACTIVE','new_status':'SUSPENDED'},
                )
                return 'SUSPENDED'

        outcomes = self._run_pair(match_once, suspend_vehicle)
        self.assertIn('SUSPENDED', outcomes)
        vehicle.refresh_from_db()
        waiting.refresh_from_db()
        self.assertEqual(vehicle.status, 'SUSPENDED')
        self.assertEqual(waiting.status, 'REQUESTED')
        self.assertFalse(PoolMembership.objects.filter(
            ride_request=waiting, closed_at__isnull=True,
        ).exists())
        self.assertFalse(Pool.objects.filter(
            vehicle_id=vehicle.pk,
            status__in=['OPEN','ACCEPTED','DRIVER_ARRIVED','STARTED','INTERRUPTED'],
        ).exists())

    def test_booking_races_with_vehicle_suspension_without_double_releasing_seats(self):
        with transaction.atomic():
            RideRequest.objects.filter(pk=self.seed_ride.pk).update(status='MATCHED')
            RideStatusHistory.objects.create(
                ride_request_id=self.seed_ride.pk, pool_id=self.pool.pk,
                from_status='REQUESTED', to_status='MATCHED', actor_type='SYSTEM',
                changed_by=None,
            )
        waiting_user = self.user(120, 'PASSENGER', 'FEMALE')
        waiting = self.ride(waiting_user)
        admin = UserAccount.objects.create_superuser(
            phone='+8801700099120', full_name='B7 Suspension Admin',
            password='local-only-B7-test-Password-91!',
        )

        def suspend_vehicle():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                    cursor.execute("SET LOCAL statement_timeout = '10s'")
                self._lock(Vehicle.objects.filter(pk=self.vehicle.pk))
                pools = list(Pool.objects.filter(
                    vehicle_id=self.vehicle.pk, status__in=['OPEN', 'ACCEPTED', 'DRIVER_ARRIVED'],
                ).order_by('pk'))
                for candidate in pools:
                    pool = self._lock(Pool.objects.filter(pk=candidate.pk))
                    memberships = list(PoolMembership.objects.filter(
                        pool_id=pool.pk, closed_at__isnull=True,
                    ).order_by('ride_request_id'))
                    for membership in memberships:
                        ride = self._lock(RideRequest.objects.filter(pk=membership.ride_request_id))
                        stamp = timezone.now()
                        PoolMembership.objects.filter(pk=membership.pk).update(
                            closed_at=stamp, close_reason='UNASSIGNED',
                        )
                        RideRequest.objects.filter(pk=ride.pk).update(
                            status='REQUESTED', queued_at=stamp,
                        )
                        RideStatusHistory.objects.create(
                            ride_request_id=ride.pk, pool_id=pool.pk,
                            from_status=ride.status, to_status='REQUESTED',
                            actor_type='ADMIN', changed_by=admin, reason='vehicle suspended',
                        )
                    Pool.objects.filter(pk=pool.pk).update(
                        status='UNASSIGNED', closed_at=timezone.now(),
                        closed_by_type='ADMIN', closed_by_user_id=admin.pk,
                        closed_reason='vehicle suspended', seats_taken=0,
                    )
                Vehicle.objects.filter(pk=self.vehicle.pk).update(status='SUSPENDED')
                DriverProfile.objects.update_or_create(
                    user_id=self.driver.pk, defaults={'is_online': False},
                )
                AdminAuditLog.objects.create(
                    admin=admin, action='VEHICLE_SUSPEND', target_type='VEHICLE',
                    target_id=self.vehicle.pk, reason='B7 concurrency verification',
                    metadata={'previous_status': 'ACTIVE', 'new_status': 'SUSPENDED'},
                )
                return 'SUSPENDED'

        outcomes = self._run_pair(
            suspend_vehicle,
            lambda: self._book_waiting_ride(self.vehicle.pk, self.driver.pk, self.pool.pk, waiting.pk),
        )
        self.assertIn('SUSPENDED', outcomes)
        self.vehicle.refresh_from_db()
        self.pool.refresh_from_db()
        self.assertEqual(self.vehicle.status, 'SUSPENDED')
        self.assertEqual(self.pool.status, 'UNASSIGNED')
        self.assertEqual(self.pool.seats_taken, 0)
        active = PoolMembership.objects.filter(pool=self.pool, closed_at__isnull=True)
        self.assertFalse(active.exists())
        expected_closed = 2 if 'BOOKED' in outcomes else 1
        self.assertEqual(PoolMembership.objects.filter(
            pool=self.pool, close_reason='UNASSIGNED',
        ).count(), expected_closed)
        self.assertEqual(RideRequest.objects.get(pk=self.seed_ride.pk).status, 'REQUESTED')
        self.assertEqual(RideRequest.objects.get(pk=waiting.pk).status, 'REQUESTED')

    def test_accept_timeout_race_serializes_on_pool_and_has_one_terminal_outcome(self):
        ride = self.seed_ride
        with transaction.atomic():
            RideRequest.objects.filter(pk=ride.pk).update(status='MATCHED')
            RideStatusHistory.objects.create(
                ride_request_id=ride.pk, pool_id=self.pool.pk, from_status='REQUESTED',
                to_status='MATCHED', actor_type='SYSTEM', changed_by=None,
            )

        def accept():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                pool = self._lock(Pool.objects.filter(pk=self.pool.pk))
                if pool.status != 'OPEN':
                    return 'LOST'
                ride_row = self._lock(RideRequest.objects.filter(pk=ride.pk))
                Pool.objects.filter(pk=pool.pk).update(status='ACCEPTED')
                RideRequest.objects.filter(pk=ride.pk).update(status='ACCEPTED')
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk, pool_id=pool.pk, from_status='MATCHED',
                    to_status='ACCEPTED', actor_type='DRIVER', changed_by=self.driver,
                )
                return 'ACCEPTED'

        def timeout():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                pool = self._lock(Pool.objects.filter(pk=self.pool.pk))
                if pool.status != 'OPEN':
                    return 'LOST'
                ride_row = self._lock(RideRequest.objects.filter(pk=ride.pk))
                stamp = timezone.now()
                Pool.objects.filter(pk=pool.pk).update(
                    status='UNASSIGNED', closed_at=stamp, closed_by_type='SYSTEM',
                    closed_by_user_id=None, closed_reason='acceptance timeout', seats_taken=0,
                )
                PoolMembership.objects.filter(pk=self.seed_membership.pk).update(
                    closed_at=stamp, close_reason='UNASSIGNED',
                )
                RideRequest.objects.filter(pk=ride.pk).update(status='REQUESTED', queued_at=stamp)
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk, pool_id=pool.pk, from_status='MATCHED',
                    to_status='REQUESTED', actor_type='SYSTEM', changed_by=None,
                    reason='acceptance timeout',
                )
                return 'UNASSIGNED'

        outcomes = self._run_pair(accept, timeout)
        self.assertEqual(sum(result in ('ACCEPTED', 'UNASSIGNED') for result in outcomes), 1)
        self.pool.refresh_from_db()
        self.assertIn(self.pool.status, ('ACCEPTED', 'UNASSIGNED'))

    def test_booking_races_with_driver_accept_without_partial_pool_state(self):
        with transaction.atomic():
            RideRequest.objects.filter(pk=self.seed_ride.pk).update(status='MATCHED')
            RideStatusHistory.objects.create(
                ride_request_id=self.seed_ride.pk, pool_id=self.pool.pk,
                from_status='REQUESTED', to_status='MATCHED', actor_type='SYSTEM',
                changed_by=None,
            )
        waiting_user = self.user(118, 'PASSENGER', 'FEMALE')
        waiting = self.ride(waiting_user)

        def accept_pool():
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                    cursor.execute("SET LOCAL statement_timeout = '10s'")
                self._lock(Vehicle.objects.filter(pk=self.vehicle.pk))
                self._lock(UserAccount.objects.filter(pk=self.driver.pk))
                pool = self._lock(Pool.objects.filter(pk=self.pool.pk))
                if pool.status != 'OPEN':
                    return 'ACCEPT_LOST'
                memberships = list(PoolMembership.objects.filter(
                    pool_id=pool.pk, closed_at__isnull=True,
                ).order_by('ride_request_id'))
                rides = [self._lock(RideRequest.objects.filter(pk=m.ride_request_id)) for m in memberships]
                Pool.objects.filter(pk=pool.pk).update(status='ACCEPTED')
                for ride in rides:
                    if ride.status != 'MATCHED':
                        return 'ACCEPT_LOST'
                    RideRequest.objects.filter(pk=ride.pk).update(status='ACCEPTED')
                    RideStatusHistory.objects.create(
                        ride_request_id=ride.pk, pool_id=pool.pk,
                        from_status='MATCHED', to_status='ACCEPTED', actor_type='DRIVER',
                        changed_by=self.driver,
                    )
                return 'ACCEPTED'

        outcomes = self._run_pair(
            accept_pool,
            lambda: self._book_waiting_ride(self.vehicle.pk, self.driver.pk, self.pool.pk, waiting.pk),
        )
        self.pool.refresh_from_db()
        self.assertEqual(self.pool.status, 'ACCEPTED')
        active = list(PoolMembership.objects.filter(pool=self.pool, closed_at__isnull=True))
        self.assertEqual(self.pool.seats_taken, sum(m.seats for m in active))
        for membership in active:
            self.assertEqual(RideRequest.objects.get(pk=membership.ride_request_id).status, 'ACCEPTED')
        self.assertIn('ACCEPTED', outcomes)
        self.assertTrue(set(outcomes).issubset({'ACCEPTED', 'BOOKED', 'NO_SEAT_OR_CLOSED'}))

    def test_invalid_ride_transition_is_rejected_and_rolled_back(self):
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                RideRequest.objects.filter(pk=self.seed_ride.pk).update(
                    status='COMPLETED', ended_at=timezone.now(),
                )
                RideStatusHistory.objects.create(
                    ride_request_id=self.seed_ride.pk, pool_id=self.pool.pk,
                    from_status='REQUESTED', to_status='COMPLETED', actor_type='DRIVER',
                    changed_by=self.driver,
                )
                with connection.cursor() as cursor:
                    cursor.execute('SET CONSTRAINTS trg_t4_history_pairing IMMEDIATE')
        self.seed_ride.refresh_from_db()
        self.assertEqual(self.seed_ride.status, 'REQUESTED')

    def _consume_rate_limit(self, scope, key, window_seconds, limit):
        now = timezone.now()
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO rate_limit_counter
                     (scope, key, window_started_at, window_seconds, request_count)
                   VALUES (%s, %s, %s, %s, 1)
                   ON CONFLICT (scope, key) DO UPDATE SET
                     window_started_at = CASE WHEN rate_limit_counter.window_started_at
                       + rate_limit_counter.window_seconds * interval '1 second' <= EXCLUDED.window_started_at
                       THEN EXCLUDED.window_started_at ELSE rate_limit_counter.window_started_at END,
                     window_seconds = EXCLUDED.window_seconds,
                     request_count = CASE WHEN rate_limit_counter.window_started_at
                       + rate_limit_counter.window_seconds * interval '1 second' <= EXCLUDED.window_started_at
                       THEN 1 ELSE rate_limit_counter.request_count + 1 END
                   WHERE rate_limit_counter.window_started_at
                       + rate_limit_counter.window_seconds * interval '1 second' <= EXCLUDED.window_started_at
                      OR rate_limit_counter.request_count < %s
                   RETURNING request_count""",
                [scope, key, now, window_seconds, limit],
            )
            return cursor.fetchone() is not None

    def test_otp_fixed_window_limits_are_atomic_under_concurrent_sends(self):
        def run_many(count, fn):
            barrier = threading.Barrier(count)
            def worker(i):
                close_old_connections()
                try:
                    barrier.wait(timeout=15)
                    return fn(i)
                finally:
                    connections.close_all()
            with ThreadPoolExecutor(max_workers=count) as executor:
                return list(executor.map(worker, range(count)))

        phone_results = run_many(40, lambda _: self._consume_rate_limit('OTP_PHONE', 'b7-phone-key', 900, 3))
        ip_results = run_many(50, lambda _: self._consume_rate_limit('OTP_IP', 'b7-ip-key', 900, 10))
        cooldown_results = run_many(30, lambda _: self._consume_rate_limit('OTP_COOLDOWN', 'b7-cooldown-key', 60, 1))
        self.assertEqual(sum(phone_results), 3)
        self.assertEqual(sum(ip_results), 10)
        self.assertEqual(sum(cooldown_results), 1)
        RateLimitCounter.objects.filter(scope='OTP_PHONE', key='b7-phone-key').update(
            window_started_at=timezone.now() - timedelta(minutes=16), request_count=3,
        )
        self.assertTrue(self._consume_rate_limit('OTP_PHONE', 'b7-phone-key', 900, 3))
        counter = RateLimitCounter.objects.get(scope='OTP_PHONE', key='b7-phone-key')
        self.assertEqual(counter.request_count, 1)

    def test_otp_wrong_attempt_and_single_use_updates_are_atomic(self):
        user = self.user(109, 'PASSENGER', 'FEMALE')
        created = timezone.now()
        challenge = OtpChallenge.objects.create(
            user=user, purpose='PHONE_VERIFICATION', target_phone=user.phone,
            code_hash='test-hash', delivery_mode='SIMULATED', request_ip='192.0.2.41',
            created_at=created, expires_at=created + timedelta(minutes=5),
        )

        def wrong_attempt(_):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE otp_challenge
                          SET wrong_attempts = wrong_attempts + 1,
                              invalidated_at = CASE WHEN wrong_attempts + 1 >= 5
                                                    THEN statement_timestamp() ELSE invalidated_at END
                        WHERE id = %s AND invalidated_at IS NULL AND consumed_at IS NULL
                          AND expires_at > statement_timestamp() AND wrong_attempts < 5
                        RETURNING wrong_attempts""", [challenge.pk],
                )
                row = cursor.fetchone()
                return row[0] if row else None

        wrong_results = self._run_many(8, wrong_attempt)
        self.assertEqual(sorted(value for value in wrong_results if value is not None), [1, 2, 3, 4, 5])
        challenge.refresh_from_db()
        self.assertEqual(challenge.wrong_attempts, 5)
        self.assertIsNotNone(challenge.invalidated_at)

        created2 = timezone.now()
        challenge2 = OtpChallenge.objects.create(
            user=user, purpose='PHONE_VERIFICATION', target_phone=user.phone,
            code_hash='test-hash-2', delivery_mode='SIMULATED', request_ip='192.0.2.41',
            created_at=created2, expires_at=created2 + timedelta(minutes=5),
        )
        def consume(_):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE otp_challenge SET consumed_at = statement_timestamp()
                        WHERE id = %s AND invalidated_at IS NULL AND consumed_at IS NULL
                          AND expires_at > statement_timestamp() RETURNING id""", [challenge2.pk],
                )
                return cursor.fetchone() is not None
        self.assertEqual(sum(self._run_many(2, consume)), 1)

    @staticmethod
    def _run_many(count, fn):
        barrier = threading.Barrier(count)
        def worker(i):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return fn(i)
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=count) as executor:
            return list(executor.map(worker, range(count)))

    def test_login_ip_failure_counter_caps_at_twenty(self):
        stamp = timezone.now()
        def fail(_):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO login_ip_state (ip, window_started_at, failed_count, blocked_until)
                       VALUES ('192.0.2.42', %s, 1, NULL)
                       ON CONFLICT (ip) DO UPDATE SET
                         window_started_at = CASE WHEN login_ip_state.window_started_at
                           + interval '15 minutes' <= statement_timestamp()
                           THEN statement_timestamp() ELSE login_ip_state.window_started_at END,
                         failed_count = CASE WHEN login_ip_state.window_started_at
                           + interval '15 minutes' <= statement_timestamp()
                           THEN 1 ELSE LEAST(login_ip_state.failed_count + 1, 20) END,
                         blocked_until = CASE WHEN login_ip_state.window_started_at
                           + interval '15 minutes' <= statement_timestamp()
                           THEN NULL WHEN login_ip_state.failed_count + 1 >= 20
                           THEN COALESCE(login_ip_state.blocked_until, statement_timestamp() + interval '15 minutes')
                           ELSE login_ip_state.blocked_until END
                       WHERE login_ip_state.window_started_at + interval '15 minutes' <= statement_timestamp()
                          OR login_ip_state.failed_count < 20
                       RETURNING failed_count""", [stamp],
                )
                return cursor.fetchone() is not None
        counted = self._run_many(60, fail)
        row = LoginIpState.objects.get(ip='192.0.2.42')
        self.assertEqual(sum(counted), 20)
        self.assertEqual(row.failed_count, 20)
        self.assertIsNotNone(row.blocked_until)

    def test_account_failed_login_counter_caps_at_five(self):
        user = self.user(110, 'PASSENGER', 'FEMALE')
        def fail(_):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE user_account
                          SET failed_login_count = failed_login_count + 1,
                              login_locked_until = CASE WHEN failed_login_count + 1 >= 5
                                THEN COALESCE(login_locked_until, statement_timestamp() + interval '15 minutes')
                                ELSE login_locked_until END
                        WHERE id = %s AND failed_login_count < 5
                        RETURNING failed_login_count""", [user.pk],
                )
                row = cursor.fetchone()
                return row[0] if row else None
        outcomes = self._run_many(12, fail)
        user.refresh_from_db()
        self.assertEqual(sorted(value for value in outcomes if value is not None), [1, 2, 3, 4, 5])
        self.assertEqual(user.failed_login_count, 5)
        self.assertIsNotNone(user.login_locked_until)

    def test_security_event_mixed_type_upsert_is_atomic_and_deduplicated(self):
        from adminops.models import SecurityEvent

        admin = UserAccount.objects.create_superuser(
            phone='+8801700099121', full_name='B7 Security Admin',
            password='local-only-B7-test-Password-91!',
        )
        bucket = timezone.now().replace(second=0, microsecond=0)

        def record(event_type):
            unauth = int(event_type == 'UNAUTHENTICATED_ACCESS')
            denied = int(event_type == 'ADMIN_ENDPOINT_DENIED')
            other = int(event_type == 'OTHER_UNAUTHORIZED')
            user_id = admin.pk if denied else None
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO security_event
                         (ip, endpoint, method, event_type, user_id, status_code, minute_bucket,
                          attempt_count, unauthenticated_count, admin_denied_count, other_count,
                          first_seen_at, last_seen_at)
                       VALUES ('192.0.2.77', '/admin/audit/', 'GET', %s, %s, %s, %s,
                               1, %s, %s, %s, statement_timestamp(), statement_timestamp())
                       ON CONFLICT (ip, endpoint, minute_bucket) DO UPDATE SET
                         attempt_count = security_event.attempt_count + 1,
                         unauthenticated_count = security_event.unauthenticated_count + EXCLUDED.unauthenticated_count,
                         admin_denied_count = security_event.admin_denied_count + EXCLUDED.admin_denied_count,
                         other_count = security_event.other_count + EXCLUDED.other_count,
                         last_seen_at = GREATEST(security_event.last_seen_at, EXCLUDED.last_seen_at)""",
                    [event_type, user_id, 401 if unauth else 403, bucket, unauth, denied, other],
                )

        events = ['UNAUTHENTICATED_ACCESS'] * 20 + ['ADMIN_ENDPOINT_DENIED'] * 20
        self._run_many(len(events), lambda i: record(events[i]))
        rows = SecurityEvent.objects.filter(
            ip='192.0.2.77', endpoint='/admin/audit/', minute_bucket=bucket,
        )
        self.assertEqual(rows.count(), 1)
        row = rows.get()
        self.assertEqual(row.attempt_count, 40)
        self.assertEqual(row.unauthenticated_count, 20)
        self.assertEqual(row.admin_denied_count, 20)
        self.assertEqual(row.other_count, 0)

    def test_user_no_key_update_does_not_deadlock_with_notification_fk_key_share(self):
        from notifications.models import Notification

        user_locked = threading.Event()
        insert_done = threading.Event()
        errors = []

        def eligibility_change():
            close_old_connections()
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                        cursor.execute("SET LOCAL statement_timeout = '10s'")
                    self._lock(UserAccount.objects.filter(pk=self.driver.pk))
                    user_locked.set()
                    if not insert_done.wait(timeout=8):
                        raise AssertionError('notification worker did not complete')
                    UserAccount.objects.filter(pk=self.driver.pk).update(suspended_at=timezone.now())
            except BaseException as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        def insert_notification():
            close_old_connections()
            try:
                if not user_locked.wait(timeout=8):
                    raise AssertionError('user row was not locked')
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                    Notification.objects.create(
                        recipient_id=self.driver.pk, type='DRIVER_POOL_ASSIGNED', pool_id=self.pool.pk,
                    )
                insert_done.set()
            except BaseException as exc:
                errors.append(exc)
                insert_done.set()
            finally:
                connections.close_all()

        threads = [threading.Thread(target=eligibility_change), threading.Thread(target=insert_notification)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=12)
        self.assertFalse(any(thread.is_alive() for thread in threads), 'user/FK lock interaction deadlocked')
        if errors:
            raise errors[0]
        self.assertEqual(Notification.objects.filter(recipient=self.driver).count(), 1)

    def test_pool_for_no_key_update_avoids_composite_payment_fk_deadlock(self):
        second_passenger = self.user(111, 'PASSENGER', 'MALE')
        second_ride = self.ride(second_passenger)
        with transaction.atomic():
            PoolMembership.objects.create(
                pool=self.pool, ride_request=second_ride, seats=1,
                subtotal_poisha=6000, discount_poisha=0, final_poisha=6000,
            )
            Pool.objects.filter(pk=self.pool.pk).update(seats_taken=2)
        # Move both rides through the documented lifecycle, retaining one active ride.
        rides = [self.seed_ride, second_ride]
        status_steps = [
            ('MATCHED', 'SYSTEM', None, None),
            ('ACCEPTED', 'DRIVER', self.driver, 'ACCEPTED'),
            ('DRIVER_ARRIVED', 'DRIVER', self.driver, 'DRIVER_ARRIVED'),
            ('STARTED', 'DRIVER', self.driver, 'STARTED'),
        ]
        for status, actor_type, actor, pool_status in status_steps:
            with transaction.atomic():
                for ride in rides:
                    previous = RideRequest.objects.get(pk=ride.pk).status
                    RideRequest.objects.filter(pk=ride.pk).update(status=status)
                    RideStatusHistory.objects.create(
                        ride_request_id=ride.pk, pool_id=self.pool.pk, from_status=previous,
                        to_status=status, actor_type=actor_type, changed_by=actor,
                    )
                if pool_status:
                    Pool.objects.filter(pk=self.pool.pk).update(status=pool_status)
        completed_at = timezone.now()
        with transaction.atomic():
            RideRequest.objects.filter(pk=self.seed_ride.pk).update(
                status='COMPLETED', ended_at=completed_at,
            )
            RideStatusHistory.objects.create(
                ride_request_id=self.seed_ride.pk, pool_id=self.pool.pk,
                from_status='STARTED', to_status='COMPLETED', actor_type='DRIVER',
                changed_by=self.driver,
            )
            PoolMembership.objects.filter(pk=self.seed_membership.pk).update(
                closed_at=completed_at, close_reason='COMPLETED',
            )
            Pool.objects.filter(pk=self.pool.pk).update(seats_taken=1)
        interrupted_at = timezone.now()
        with transaction.atomic():
            RideRequest.objects.filter(pk=second_ride.pk).update(
                status='INTERRUPTED', interrupted_at=interrupted_at,
            )
            RideStatusHistory.objects.create(
                ride_request_id=second_ride.pk, pool_id=self.pool.pk,
                from_status='STARTED', to_status='INTERRUPTED', actor_type='DRIVER',
                changed_by=self.driver, reason='Temporary interruption',
            )
            Pool.objects.filter(pk=self.pool.pk).update(status='INTERRUPTED')

        ride_locked = threading.Event()
        pool_locked = threading.Event()
        errors = []

        def mark_paid():
            close_old_connections()
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                        cursor.execute("SET LOCAL statement_timeout = '10s'")
                    self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
                    ride_locked.set()
                    if not pool_locked.wait(timeout=8):
                        raise AssertionError('pool-lock worker did not proceed')
                    PoolMembership.objects.filter(pk=self.seed_membership.pk).update(
                        payment_status='PAID', paid_at=timezone.now(), paid_by_driver_id=self.driver.pk,
                    )
            except BaseException as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        def pool_then_ride():
            close_old_connections()
            try:
                if not ride_locked.wait(timeout=8):
                    raise AssertionError('payment worker did not lock ride')
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                        cursor.execute("SET LOCAL statement_timeout = '10s'")
                    self._lock(Pool.objects.filter(pk=self.pool.pk))
                    pool_locked.set()
                    self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
            except BaseException as exc:
                errors.append(exc)
                pool_locked.set()
            finally:
                connections.close_all()

        threads = [threading.Thread(target=mark_paid), threading.Thread(target=pool_then_ride)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertFalse(any(thread.is_alive() for thread in threads), 'Pool/Ride/FK lock cycle detected')
        if errors:
            raise errors[0]
        self.seed_membership.refresh_from_db()
        self.assertEqual(self.seed_membership.payment_status, 'PAID')

    def test_concurrent_matching_creates_at_most_one_nonterminal_pool_per_vehicle(self):
        match_driver = self.user(117, 'DRIVER', 'MALE')
        match_vehicle = Vehicle.objects.create(
            driver=match_driver, vehicle_type='PRIVATE_CAR', model_name='B7 concurrent match vehicle',
            ac_type='AC', capacity=3,
        )
        passenger_a = self.user(115, 'PASSENGER', 'FEMALE')
        passenger_b = self.user(116, 'PASSENGER', 'MALE')
        rides = [self.ride(passenger_a), self.ride(passenger_b)]

        def match(ride_id):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                    cursor.execute("SET LOCAL statement_timeout = '10s'")
                vehicle = self._lock(Vehicle.objects.filter(pk=match_vehicle.pk))
                if vehicle.status != 'ACTIVE':
                    return 'INELIGIBLE'
                existing = Pool.objects.filter(
                    vehicle_id=vehicle.pk,
                    status__in=['OPEN', 'ACCEPTED', 'DRIVER_ARRIVED', 'STARTED', 'INTERRUPTED'],
                ).exists()
                if existing:
                    return 'POOL_EXISTS'
                ride = RideRequest.objects.get(pk=ride_id)
                Pool.objects.create(
                    vehicle_id=vehicle.pk, driver_id=match_driver.pk, status='OPEN',
                    capacity_snapshot=vehicle.capacity, seats_taken=ride.seats,
                )
                pool = Pool.objects.get(vehicle_id=vehicle.pk, status='OPEN')
                PoolMembership.objects.create(
                    pool=pool, ride_request=ride, seats=ride.seats,
                    subtotal_poisha=6000, discount_poisha=0, final_poisha=6000,
                )
                RideRequest.objects.filter(pk=ride.pk).update(status='MATCHED')
                RideStatusHistory.objects.create(
                    ride_request_id=ride.pk, pool_id=pool.pk, from_status='REQUESTED',
                    to_status='MATCHED', actor_type='SYSTEM', changed_by=None,
                )
                return 'CREATED'

        outcomes = self._run_pair(
            lambda: match(rides[0].pk), lambda: match(rides[1].pk),
        )
        self.assertEqual(outcomes.count('CREATED'), 1)
        self.assertEqual(Pool.objects.filter(
            vehicle_id=match_vehicle.pk,
            status__in=['OPEN', 'ACCEPTED', 'DRIVER_ARRIVED', 'STARTED', 'INTERRUPTED'],
        ).count(), 1)

    def _complete_seed_ride_for_payment(self):
        for status, actor_type, actor, pool_status in [
            ('MATCHED', 'SYSTEM', None, None),
            ('ACCEPTED', 'DRIVER', self.driver, 'ACCEPTED'),
            ('DRIVER_ARRIVED', 'DRIVER', self.driver, 'DRIVER_ARRIVED'),
            ('STARTED', 'DRIVER', self.driver, 'STARTED'),
        ]:
            with transaction.atomic():
                previous = RideRequest.objects.get(pk=self.seed_ride.pk).status
                RideRequest.objects.filter(pk=self.seed_ride.pk).update(status=status)
                RideStatusHistory.objects.create(
                    ride_request_id=self.seed_ride.pk, pool_id=self.pool.pk,
                    from_status=previous, to_status=status, actor_type=actor_type,
                    changed_by=actor,
                )
                if pool_status:
                    Pool.objects.filter(pk=self.pool.pk).update(status=pool_status)
        completed_at = timezone.now()
        with transaction.atomic():
            RideRequest.objects.filter(pk=self.seed_ride.pk).update(
                status='COMPLETED', ended_at=completed_at,
            )
            RideStatusHistory.objects.create(
                ride_request_id=self.seed_ride.pk, pool_id=self.pool.pk,
                from_status='STARTED', to_status='COMPLETED', actor_type='DRIVER',
                changed_by=self.driver,
            )
            PoolMembership.objects.filter(pk=self.seed_membership.pk).update(
                closed_at=completed_at, close_reason='COMPLETED',
            )
            Pool.objects.filter(pk=self.pool.pk).update(
                status='COMPLETED', closed_at=completed_at, closed_by_type='DRIVER',
                closed_by_user_id=self.driver.pk, seats_taken=0,
            )

    def test_payment_method_change_races_with_paid_marking_under_ride_lock(self):
        self._complete_seed_ride_for_payment()

        paid_owns_ride = threading.Event()
        change_attempting_lock = threading.Event()
        outcomes = []
        errors = []

        def mark_paid():
            close_old_connections()
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                    self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
                    paid_owns_ride.set()
                    if not change_attempting_lock.wait(timeout=8):
                        raise AssertionError('payment-method worker did not reach the lock')
                    PoolMembership.objects.filter(pk=self.seed_membership.pk).update(
                        payment_status='PAID', paid_at=timezone.now(),
                        paid_by_driver_id=self.driver.pk,
                    )
                outcomes.append('PAID')
            except BaseException as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        def change_method():
            close_old_connections()
            try:
                if not paid_owns_ride.wait(timeout=8):
                    raise AssertionError('payment worker did not lock ride')
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                    change_attempting_lock.set()
                    ride = self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
                    membership = PoolMembership.objects.get(pk=self.seed_membership.pk)
                    if membership.payment_status == 'PAID':
                        outcomes.append('CHANGE_BLOCKED')
                    else:
                        RideRequest.objects.filter(pk=ride.pk).update(
                            payment_method='BKASH', payment_method_updated_at=timezone.now(),
                        )
                        outcomes.append('METHOD_CHANGED')
            except BaseException as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=mark_paid), threading.Thread(target=change_method)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=12)
        self.assertFalse(any(thread.is_alive() for thread in threads), 'payment/method race hung')
        if errors:
            raise errors[0]
        self.assertCountEqual(outcomes, ['PAID', 'CHANGE_BLOCKED'])
        self.seed_membership.refresh_from_db()
        self.seed_ride.refresh_from_db()
        self.assertEqual(self.seed_membership.payment_status, 'PAID')
        self.assertEqual(self.seed_ride.payment_method, 'CASH')

    def test_prepaid_method_change_serializes_before_paid_marking(self):
        self._complete_seed_ride_for_payment()
        method_owns_ride = threading.Event()
        payment_attempting_ride = threading.Event()
        outcomes = []
        errors = []

        def change_method():
            close_old_connections()
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                    self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
                    method_owns_ride.set()
                    if not payment_attempting_ride.wait(timeout=8):
                        raise AssertionError('payment worker did not contend for the ride lock')
                    RideRequest.objects.filter(pk=self.seed_ride.pk).update(
                        payment_method='BKASH', payment_method_updated_at=timezone.now(),
                    )
                outcomes.append('METHOD_CHANGED')
            except BaseException as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        def mark_paid():
            close_old_connections()
            try:
                if not method_owns_ride.wait(timeout=8):
                    raise AssertionError('method-change worker did not lock ride')
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                    payment_attempting_ride.set()
                    self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
                    PoolMembership.objects.filter(pk=self.seed_membership.pk).update(
                        payment_status='PAID', paid_at=timezone.now(),
                        paid_by_driver_id=self.driver.pk,
                    )
                outcomes.append('PAID')
            except BaseException as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=change_method), threading.Thread(target=mark_paid)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=12)
        self.assertFalse(any(thread.is_alive() for thread in threads), 'method/payment race hung')
        if errors:
            raise errors[0]
        self.assertCountEqual(outcomes, ['METHOD_CHANGED', 'PAID'])
        self.seed_ride.refresh_from_db()
        self.seed_membership.refresh_from_db()
        self.assertEqual(self.seed_ride.payment_method, 'BKASH')
        self.assertEqual(self.seed_membership.payment_status, 'PAID')

    def test_d5_payment_method_change_is_allowed_while_membership_is_unpaid(self):
        updated_at = timezone.now()
        with transaction.atomic():
            RideRequest.objects.filter(pk=self.seed_ride.pk).update(
                payment_method='BKASH', payment_method_updated_at=updated_at,
            )
        self.seed_ride.refresh_from_db()
        self.seed_membership.refresh_from_db()
        self.assertEqual(self.seed_ride.payment_method, 'BKASH')
        self.assertEqual(self.seed_ride.payment_method_updated_at, updated_at)
        self.assertEqual(self.seed_membership.payment_status, 'UNPAID')

    def test_d5_payment_method_change_is_rejected_after_membership_is_paid(self):
        self._complete_seed_ride_for_payment()
        with transaction.atomic():
            PoolMembership.objects.filter(pk=self.seed_membership.pk).update(
                payment_status='PAID', paid_at=timezone.now(),
                paid_by_driver_id=self.driver.pk,
            )
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                RideRequest.objects.filter(pk=self.seed_ride.pk).update(
                    payment_method='BKASH', payment_method_updated_at=timezone.now(),
                )
        self.seed_ride.refresh_from_db()
        self.seed_membership.refresh_from_db()
        self.assertEqual(self.seed_ride.payment_method, 'CASH')
        self.assertEqual(self.seed_membership.payment_status, 'PAID')

    def _assert_global_user_pool_ride_fk_order(self, actor):
        """Exercise S-A/S-B's hidden history-FK KEY SHARE edge with separate connections."""
        vehicle_locked = threading.Event()
        pool_locked = threading.Event()
        errors = []

        def user_to_pool():
            close_old_connections()
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                        cursor.execute("SET LOCAL statement_timeout = '10s'")
                    self._lock(Vehicle.objects.filter(pk=self.vehicle.pk))
                    self._lock(UserAccount.objects.filter(pk=actor.pk))
                    vehicle_locked.set()
                    if not pool_locked.wait(timeout=8):
                        raise AssertionError('pool/ride transaction did not acquire its locks')
                    self._lock(Pool.objects.filter(pk=self.pool.pk))
            except BaseException as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        def pool_ride_then_fk_key_share():
            close_old_connections()
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                        cursor.execute("SET LOCAL statement_timeout = '10s'")
                    self._lock(Pool.objects.filter(pk=self.pool.pk))
                    self._lock(RideRequest.objects.filter(pk=self.seed_ride.pk))
                    pool_locked.set()
                    if not vehicle_locked.wait(timeout=8):
                        raise AssertionError('user transaction did not acquire the earlier locks')
                    # Inserting history takes the same FK KEY SHARE on UserAccount
                    # that caused the approved S-A/S-B hidden lock cycle.
                    with connection.cursor() as cursor:
                        cursor.execute(
                            'SELECT id FROM user_account WHERE id = %s FOR KEY SHARE', [actor.pk],
                        )
            except BaseException as exc:
                errors.append(exc)
                pool_locked.set()
            finally:
                connections.close_all()

        threads = [threading.Thread(target=user_to_pool), threading.Thread(target=pool_ride_then_fk_key_share)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=12)
        self.assertFalse(any(thread.is_alive() for thread in threads), 'S-A/S-B lock order deadlocked')
        if errors:
            raise errors[0]

    def test_s_a_driver_unassign_history_fk_and_driver_suspension_lock_order(self):
        self._assert_global_user_pool_ride_fk_order(self.driver)

    def test_s_b_passenger_cancel_history_fk_and_passenger_suspension_lock_order(self):
        self._assert_global_user_pool_ride_fk_order(self.seed_passenger)

    def test_notification_is_invisible_before_commit_and_rolled_back_with_business_transaction(self):
        from notifications.models import Notification

        notification_driver = self.user(121, 'DRIVER', 'MALE')
        notification_vehicle = Vehicle.objects.create(
            driver=notification_driver, vehicle_type='PRIVATE_CAR',
            model_name='B7 notification vehicle', ac_type='AC', capacity=3,
        )
        notification_seed_passenger = self.user(122, 'PASSENGER', 'FEMALE')
        notification_pool, _, _ = self.pool_with_member(
            notification_driver, notification_vehicle, notification_seed_passenger, capacity=3,
        )

        def exercise(rollback, expected_before, expected_after):
            passenger = self.user(130 + expected_before, 'PASSENGER', 'FEMALE')
            ride = self.ride(passenger)
            inserted = threading.Event()
            reader_finished = threading.Event()
            observed_before_commit = []
            errors = []

            def business_transaction():
                close_old_connections()
                try:
                    with transaction.atomic():
                        # Reproduce matching's transaction order: create the actual
                        # membership first, then insert its notification before commit.
                        self._lock(Vehicle.objects.filter(pk=notification_vehicle.pk))
                        self._lock(UserAccount.objects.filter(pk=passenger.pk))
                        pool = self._lock(Pool.objects.filter(pk=notification_pool.pk))
                        ride_row = self._lock(RideRequest.objects.filter(pk=ride.pk))
                        PoolMembership.objects.create(
                            pool=pool, ride_request=ride_row, seats=ride_row.seats,
                            subtotal_poisha=6000, discount_poisha=0, final_poisha=6000,
                        )
                        Pool.objects.filter(pk=pool.pk).update(seats_taken=pool.seats_taken + ride_row.seats)
                        RideRequest.objects.filter(pk=ride_row.pk).update(status='MATCHED')
                        RideStatusHistory.objects.create(
                            ride_request_id=ride_row.pk, pool_id=pool.pk,
                            from_status='REQUESTED', to_status='MATCHED', actor_type='SYSTEM',
                            changed_by=None,
                        )
                        Notification.objects.create(
                            recipient_id=notification_driver.pk, type='DRIVER_POOL_ASSIGNED',
                            pool_id=notification_pool.pk,
                        )
                        inserted.set()
                        if not reader_finished.wait(timeout=8):
                            raise AssertionError('independent reader did not check visibility')
                        if rollback:
                            raise RuntimeError('intentional notification rollback check')
                except RuntimeError as exc:
                    if not rollback:
                        errors.append(exc)
                except BaseException as exc:
                    errors.append(exc)
                finally:
                    connections.close_all()

            def independent_reader():
                close_old_connections()
                try:
                    if not inserted.wait(timeout=8):
                        raise AssertionError('notification transaction did not insert')
                    observed_before_commit.append(Notification.objects.filter(
                        recipient_id=notification_driver.pk, type='DRIVER_POOL_ASSIGNED',
                        pool_id=notification_pool.pk,
                    ).count())
                except BaseException as exc:
                    errors.append(exc)
                finally:
                    reader_finished.set()
                    connections.close_all()

            threads = [threading.Thread(target=business_transaction), threading.Thread(target=independent_reader)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=12)
            self.assertFalse(any(thread.is_alive() for thread in threads), 'notification visibility check hung')
            if errors:
                raise errors[0]
            self.assertEqual(observed_before_commit, [expected_before])
            self.assertEqual(Notification.objects.filter(
                recipient_id=notification_driver.pk, type='DRIVER_POOL_ASSIGNED', pool_id=notification_pool.pk,
            ).count(), expected_after)
            self.assertEqual(PoolMembership.objects.filter(ride_request=ride).count(), int(not rollback))

        exercise(rollback=False, expected_before=0, expected_after=1)
        exercise(rollback=True, expected_before=1, expected_after=1)

    def test_mid_transaction_failure_rolls_back_status_history_and_membership(self):
        original_history = RideStatusHistory.objects.filter(ride_request=self.seed_ride).count()
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                RideRequest.objects.filter(pk=self.seed_ride.pk).update(status='MATCHED')
                RideStatusHistory.objects.create(
                    ride_request_id=self.seed_ride.pk, pool_id=self.pool.pk,
                    from_status='REQUESTED', to_status='MATCHED',
                    actor_type='SYSTEM', changed_by=None,
                )
                PoolMembership.objects.filter(pk=self.seed_membership.pk).update(
                    subtotal_poisha=6000, final_poisha=6000,
                )
                raise RuntimeError('intentional rollback check')
        self.seed_ride.refresh_from_db()
        self.seed_membership.refresh_from_db()
        self.assertEqual(self.seed_ride.status, 'REQUESTED')
        self.assertEqual(self.seed_membership.final_poisha, 6000)
        self.assertEqual(RideStatusHistory.objects.filter(ride_request=self.seed_ride).count(), original_history)

    def test_status_change_without_history_is_rejected_by_deferred_trigger(self):
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                RideRequest.objects.filter(pk=self.seed_ride.pk).update(status='MATCHED')
                with connection.cursor() as cursor:
                    cursor.execute('SET CONSTRAINTS trg_t4_history_pairing IMMEDIATE')
        self.seed_ride.refresh_from_db()
        self.assertEqual(self.seed_ride.status, 'REQUESTED')

    def _active_service_pool(self, suffix):
        from accounts.models import DriverProfile

        driver = self.user(suffix, 'DRIVER', 'MALE')
        UserAccount.objects.filter(pk=driver.pk).update(phone_verified_at=timezone.now())
        DriverProfile.objects.create(user=driver, is_online=True)
        vehicle = Vehicle.objects.create(
            driver=driver, vehicle_type='PRIVATE_CAR', model_name=f'B7 service race {suffix}',
            ac_type='AC', capacity=3,
        )
        passenger = self.user(suffix + 100, 'PASSENGER', 'FEMALE')
        UserAccount.objects.filter(pk=passenger.pk).update(phone_verified_at=timezone.now())
        ride = self.ride(passenger, matchable=True)
        ride.refresh_from_db()
        with transaction.atomic():
            pool = Pool.objects.create(
                vehicle_id=vehicle.pk, driver_id=driver.pk,
                status='OPEN', capacity_snapshot=3, seats_taken=1,
            )
            ride.status = RideRequest.Status.MATCHED
            ride.save(update_fields=['status'])
            RideStatusHistory.objects.create(
                ride_request=ride, pool=pool, from_status='REQUESTED', to_status='MATCHED',
                actor_type='SYSTEM', changed_by=None,
            )
            membership = PoolMembership.objects.create(
                pool=pool, ride_request=ride, seats=1,
                subtotal_poisha=6000, discount_poisha=0, final_poisha=6000,
            )
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')
        return driver, vehicle, passenger, pool, ride, membership

    def _matchable_waiting_ride(self, passenger):
        ride = self.ride(passenger, matchable=True)
        ride.refresh_from_db()
        return ride

    def _admin_suspend_client_call(self, admin, target):
        from rest_framework.test import APIClient

        client = APIClient()
        client.force_authenticate(admin)
        response = client.post(
            f'/api/v1/admin/users/{target.pk}/suspend/',
            {'reason': 'B7 concurrent suspension'}, format='json',
        )
        if response.status_code != 200:
            raise AssertionError(f'Admin suspension API failed: {response.status_code} {response.data}')
        return response.status_code

    def test_s_a_admin_driver_suspension_races_with_production_driver_unassignment(self):
        from rides.services import unassign_driver_pool

        driver, _, _, pool, ride, membership = self._active_service_pool(401)
        admin = UserAccount.objects.create_superuser(
            phone='+8801700019401', full_name='B7 S-A Admin', password='local-S-A-Admin-pass-82!',
        )
        outcomes = self._run_pair(
            lambda: unassign_driver_pool(pool.pk, driver.pk, reason='B7 S-A driver unassign'),
            lambda: self._admin_suspend_client_call(admin, driver),
        )

        driver.refresh_from_db()
        pool.refresh_from_db()
        ride.refresh_from_db()
        membership.refresh_from_db()
        self.assertIsNotNone(driver.suspended_at)
        self.assertEqual(pool.status, Pool.Status.UNASSIGNED)
        self.assertEqual(ride.status, RideRequest.Status.REQUESTED)
        self.assertIsNotNone(membership.closed_at)
        self.assertEqual(len(outcomes), 2)

    def test_s_b_admin_passenger_suspension_races_with_production_passenger_cancellation(self):
        from rides.services import cancel_passenger_ride

        _, _, passenger, pool, ride, membership = self._active_service_pool(402)
        admin = UserAccount.objects.create_superuser(
            phone='+8801700019402', full_name='B7 S-B Admin', password='local-S-B-Admin-pass-82!',
        )
        outcomes = self._run_pair(
            lambda: cancel_passenger_ride(ride.pk, passenger.pk),
            lambda: self._admin_suspend_client_call(admin, passenger),
        )

        passenger.refresh_from_db()
        pool.refresh_from_db()
        ride.refresh_from_db()
        membership.refresh_from_db()
        self.assertIsNotNone(passenger.suspended_at)
        self.assertEqual(ride.status, RideRequest.Status.CANCELLED)
        self.assertIsNotNone(membership.closed_at)
        self.assertEqual(pool.status, Pool.Status.CANCELLED)
        self.assertEqual(pool.seats_taken, 0)
        self.assertEqual(
            RideStatusHistory.objects.filter(
                ride_request=ride, to_status=RideRequest.Status.CANCELLED,
            ).count(), 1,
        )
        self.assertEqual(len(outcomes), 2)

    def test_passenger_cancellation_races_with_production_driver_unassignment(self):
        from rides.services import cancel_passenger_ride, unassign_driver_pool

        driver, _, passenger, pool, ride, membership = self._active_service_pool(408)
        outcomes = self._run_pair(
            lambda: cancel_passenger_ride(ride.pk, passenger.pk),
            lambda: unassign_driver_pool(pool.pk, driver.pk, reason='B7 concurrent unassign'),
        )

        pool.refresh_from_db()
        ride.refresh_from_db()
        membership.refresh_from_db()
        cancel_history_count = RideStatusHistory.objects.filter(
            ride_request=ride, to_status=RideRequest.Status.CANCELLED,
        ).count()
        self.assertEqual(pool.seats_taken, 0)
        self.assertIsNotNone(membership.closed_at)
        if ride.status == RideRequest.Status.CANCELLED:
            self.assertEqual(cancel_history_count, 1)
            self.assertIn(pool.status, {Pool.Status.CANCELLED, Pool.Status.UNASSIGNED})
        else:
            self.assertEqual(ride.status, RideRequest.Status.REQUESTED)
            self.assertEqual(pool.status, Pool.Status.UNASSIGNED)
            self.assertEqual(membership.close_reason, PoolMembership.CloseReason.UNASSIGNED)
            self.assertEqual(cancel_history_count, 0)
        self.assertEqual(len(outcomes), 2)

    def test_passenger_deletion_races_with_production_matching_without_active_assignment(self):
        from accounts.services import request_account_deletion
        from rides.matching import match_ride

        _, _, _, pool, _, _ = self._active_service_pool(403)
        candidate = self.user(504, 'PASSENGER', 'FEMALE')
        UserAccount.objects.filter(pk=candidate.pk).update(phone_verified_at=timezone.now())
        waiting = self._matchable_waiting_ride(candidate)
        outcomes = self._run_pair(
            lambda: request_account_deletion(candidate.pk),
            lambda: match_ride(waiting.pk),
        )

        candidate.refresh_from_db()
        waiting.refresh_from_db()
        self.assertEqual(candidate.status, UserAccount.Status.DELETION_PENDING)
        self.assertFalse(PoolMembership.objects.filter(ride_request=waiting, closed_at__isnull=True).exists())
        self.assertIn(waiting.status, {RideRequest.Status.REQUESTED, RideRequest.Status.CANCELLED})
        pool.refresh_from_db()
        self.assertEqual(pool.status, Pool.Status.OPEN)
        self.assertEqual(len(outcomes), 2)

    def test_passenger_deletion_races_with_production_passenger_cancellation(self):
        from accounts.services import request_account_deletion
        from rides.services import cancel_passenger_ride

        _, _, passenger, pool, ride, membership = self._active_service_pool(409)
        outcomes = self._run_pair(
            lambda: request_account_deletion(passenger.pk),
            lambda: cancel_passenger_ride(ride.pk, passenger.pk),
        )

        passenger.refresh_from_db()
        pool.refresh_from_db()
        ride.refresh_from_db()
        membership.refresh_from_db()
        self.assertEqual(passenger.status, UserAccount.Status.DELETION_PENDING)
        self.assertEqual(ride.status, RideRequest.Status.CANCELLED)
        self.assertIsNotNone(membership.closed_at)
        self.assertEqual(pool.seats_taken, 0)
        self.assertEqual(
            RideStatusHistory.objects.filter(
                ride_request=ride, to_status=RideRequest.Status.CANCELLED,
            ).count(), 1,
        )
        self.assertEqual(len(outcomes), 2)

    def test_vehicle_suspension_races_with_production_matching_without_active_assignment(self):
        from adminops.services import suspend_vehicle
        from rides.matching import match_ride

        _, vehicle, _, pool, _, _ = self._active_service_pool(404)
        admin = UserAccount.objects.create_superuser(
            phone='+8801700019404', full_name='B7 vehicle race Admin', password='local-vehicle-race-Admin-82!',
        )
        candidate = self.user(505, 'PASSENGER', 'FEMALE')
        UserAccount.objects.filter(pk=candidate.pk).update(phone_verified_at=timezone.now())
        waiting = self._matchable_waiting_ride(candidate)
        outcomes = self._run_pair(
            lambda: suspend_vehicle(vehicle.pk, admin=admin, reason='B7 matching race'),
            lambda: match_ride(waiting.pk),
        )

        vehicle.refresh_from_db()
        pool.refresh_from_db()
        waiting.refresh_from_db()
        self.assertEqual(vehicle.status, Vehicle.Status.SUSPENDED)
        self.assertEqual(pool.status, Pool.Status.UNASSIGNED)
        self.assertFalse(PoolMembership.objects.filter(ride_request=waiting, closed_at__isnull=True).exists())
        self.assertEqual(waiting.status, RideRequest.Status.REQUESTED)
        self.assertEqual(len(outcomes), 2)

    def test_passenger_suspension_races_with_production_matching_without_active_assignment(self):
        from rides.matching import match_ride

        _, _, _, pool, _, _ = self._active_service_pool(405)
        passenger = self.user(506, 'PASSENGER', 'FEMALE')
        UserAccount.objects.filter(pk=passenger.pk).update(phone_verified_at=timezone.now())
        waiting = self._matchable_waiting_ride(passenger)
        admin = UserAccount.objects.create_superuser(
            phone='+8801700019405', full_name='B7 passenger race Admin', password='local-passenger-race-Admin-82!',
        )
        outcomes = self._run_pair(
            lambda: self._admin_suspend_client_call(admin, passenger),
            lambda: match_ride(waiting.pk),
        )

        passenger.refresh_from_db()
        waiting.refresh_from_db()
        pool.refresh_from_db()
        self.assertIsNotNone(passenger.suspended_at)
        self.assertFalse(PoolMembership.objects.filter(ride_request=waiting, closed_at__isnull=True).exists())
        self.assertIn(waiting.status, {RideRequest.Status.REQUESTED, RideRequest.Status.CANCELLED})
        self.assertEqual(pool.status, Pool.Status.OPEN)
        self.assertEqual(len(outcomes), 2)

    def test_driver_deletion_races_with_production_pool_acceptance(self):
        from accounts.services import request_account_deletion
        from rides.services import accept_pool

        driver, _, _, pool, ride, membership = self._active_service_pool(406)
        outcomes = self._run_pair(
            lambda: request_account_deletion(driver.pk),
            lambda: accept_pool(pool.pk, driver.pk),
        )

        driver.refresh_from_db()
        pool.refresh_from_db()
        ride.refresh_from_db()
        membership.refresh_from_db()
        self.assertEqual(driver.status, UserAccount.Status.DELETION_PENDING)
        self.assertEqual(pool.status, Pool.Status.UNASSIGNED)
        self.assertEqual(ride.status, RideRequest.Status.REQUESTED)
        self.assertIsNotNone(membership.closed_at)
        self.assertEqual(len(outcomes), 2)

    def test_driver_deletion_races_with_production_acceptance_timeout(self):
        from accounts.services import request_account_deletion
        from rides.services import cancel_passenger_ride, expire_open_pools

        # Retire the TransactionTestCase seed pool through the production
        # workflow; the timeout service operates on every expired OPEN pool.
        seed_ride, seed_outcome = cancel_passenger_ride(
            self.seed_ride.pk, self.seed_passenger.pk,
        )
        self.assertEqual(seed_outcome, 'OK')
        self.assertEqual(seed_ride.status, RideRequest.Status.CANCELLED)
        driver, _, _, pool, ride, membership = self._active_service_pool(407)
        expiration_time = timezone.now() + timedelta(minutes=6)
        outcomes = self._run_pair(
            lambda: request_account_deletion(driver.pk),
            lambda: expire_open_pools(now=expiration_time),
        )

        driver.refresh_from_db()
        pool.refresh_from_db()
        ride.refresh_from_db()
        membership.refresh_from_db()
        self.assertEqual(driver.status, UserAccount.Status.DELETION_PENDING)
        self.assertEqual(pool.status, Pool.Status.UNASSIGNED)
        self.assertEqual(ride.status, RideRequest.Status.REQUESTED)
        self.assertIsNotNone(membership.closed_at)
        self.assertEqual(len(outcomes), 2)

    def test_driver_deletion_races_with_production_matching_booking(self):
        from accounts.services import request_account_deletion
        from rides.matching import match_ride

        driver, _, _, pool, _, _ = self._active_service_pool(410)
        candidate = self.user(511, 'PASSENGER', 'FEMALE')
        UserAccount.objects.filter(pk=candidate.pk).update(phone_verified_at=timezone.now())
        waiting = self._matchable_waiting_ride(candidate)
        outcomes = self._run_pair(
            lambda: request_account_deletion(driver.pk),
            lambda: match_ride(waiting.pk),
        )

        driver.refresh_from_db()
        pool.refresh_from_db()
        waiting.refresh_from_db()
        self.assertEqual(driver.status, UserAccount.Status.DELETION_PENDING)
        self.assertEqual(pool.status, Pool.Status.UNASSIGNED)
        self.assertFalse(PoolMembership.objects.filter(ride_request=waiting, closed_at__isnull=True).exists())
        self.assertEqual(waiting.status, RideRequest.Status.REQUESTED)
        self.assertEqual(len(outcomes), 2)

    def test_s_c_paid_marking_api_races_with_production_interrupted_ride_cancellation(self):
        from rest_framework.test import APIClient
        from rides.services import cancel_passenger_ride

        driver = self.user(611, 'DRIVER', 'MALE')
        UserAccount.objects.filter(pk=driver.pk).update(phone_verified_at=timezone.now())
        passenger_paid = self.user(612, 'PASSENGER', 'FEMALE')
        passenger_cancel = self.user(613, 'PASSENGER', 'FEMALE')
        vehicle = Vehicle.objects.create(
            driver=driver, vehicle_type='PRIVATE_CAR', model_name='B7 S-C vehicle',
            ac_type='AC', capacity=3,
        )
        first = self.ride(passenger_paid, matchable=True)
        second = self.ride(passenger_cancel, matchable=True)
        stamp = timezone.now()
        with transaction.atomic():
            pool = Pool.objects.create(
                vehicle_id=vehicle.pk, driver_id=driver.pk,
                status=Pool.Status.OPEN, capacity_snapshot=3, seats_taken=2,
            )
            memberships = []
            for ride in (first, second):
                ride.status = RideRequest.Status.MATCHED
                ride.save(update_fields=['status'])
                RideStatusHistory.objects.create(
                    ride_request=ride, pool=pool,
                    from_status=RideRequest.Status.REQUESTED,
                    to_status=RideRequest.Status.MATCHED,
                    actor_type=RideStatusHistory.ActorType.SYSTEM,
                )
                memberships.append(PoolMembership.objects.create(
                    pool=pool, ride_request=ride, seats=1,
                    subtotal_poisha=6000, discount_poisha=1200, final_poisha=4800,
                ))

            pool.status = Pool.Status.ACCEPTED
            pool.save(update_fields=['status'])
            for ride in (first, second):
                ride.status = RideRequest.Status.ACCEPTED
                ride.save(update_fields=['status'])
                RideStatusHistory.objects.create(
                    ride_request=ride, pool=pool,
                    from_status=RideRequest.Status.MATCHED,
                    to_status=RideRequest.Status.ACCEPTED,
                    actor_type=RideStatusHistory.ActorType.DRIVER, changed_by=driver,
                )

            pool.status = Pool.Status.DRIVER_ARRIVED
            pool.save(update_fields=['status'])
            for ride in (first, second):
                ride.status = RideRequest.Status.DRIVER_ARRIVED
                ride.save(update_fields=['status'])
                RideStatusHistory.objects.create(
                    ride_request=ride, pool=pool,
                    from_status=RideRequest.Status.ACCEPTED,
                    to_status=RideRequest.Status.DRIVER_ARRIVED,
                    actor_type=RideStatusHistory.ActorType.DRIVER, changed_by=driver,
                )

            pool.status = Pool.Status.STARTED
            pool.save(update_fields=['status'])
            for ride in (first, second):
                ride.status = RideRequest.Status.STARTED
                ride.save(update_fields=['status'])
                RideStatusHistory.objects.create(
                    ride_request=ride, pool=pool,
                    from_status=RideRequest.Status.DRIVER_ARRIVED,
                    to_status=RideRequest.Status.STARTED,
                    actor_type=RideStatusHistory.ActorType.DRIVER, changed_by=driver,
                )

            first.status = RideRequest.Status.COMPLETED
            first.ended_at = stamp
            first.completion_flagged_at = stamp
            first.completion_flag_code = 'LOCATION_UNVERIFIED'
            first.save(update_fields=[
                'status', 'ended_at', 'completion_flagged_at', 'completion_flag_code',
            ])
            RideStatusHistory.objects.create(
                ride_request=first, pool=pool,
                from_status=RideRequest.Status.STARTED,
                to_status=RideRequest.Status.COMPLETED,
                actor_type=RideStatusHistory.ActorType.DRIVER, changed_by=driver,
            )
            memberships[0].closed_at = stamp
            memberships[0].close_reason = PoolMembership.CloseReason.COMPLETED
            memberships[0].save(update_fields=['closed_at', 'close_reason'])

            second.status = RideRequest.Status.INTERRUPTED
            second.interrupted_at = stamp
            second.save(update_fields=['status', 'interrupted_at'])
            RideStatusHistory.objects.create(
                ride_request=second, pool=pool,
                from_status=RideRequest.Status.STARTED,
                to_status=RideRequest.Status.INTERRUPTED,
                actor_type=RideStatusHistory.ActorType.DRIVER, changed_by=driver,
                reason='B7 S-C interrupted ride fixture',
            )
            pool.status = Pool.Status.INTERRUPTED
            pool.seats_taken = 1
            pool.save(update_fields=['status', 'seats_taken'])
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')

        def mark_paid_api():
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '10s'")
            client = APIClient()
            client.force_authenticate(driver)
            response = client.post(f'/api/v1/rides/{first.pk}/mark-paid/', {}, format='json')
            if response.status_code != 200:
                raise AssertionError(f'PAID API returned {response.status_code}: {response.data}')
            return response.status_code

        outcomes = self._run_pair(
            mark_paid_api,
            lambda: cancel_passenger_ride(second.pk, passenger_cancel.pk),
        )

        paid_result = next(result for result in outcomes if isinstance(result, int))
        cancellation_result = next(result for result in outcomes if isinstance(result, tuple))
        self.assertEqual(paid_result, 200)
        self.assertEqual(cancellation_result[1], 'OK', cancellation_result)
        memberships[0].refresh_from_db()
        memberships[1].refresh_from_db()
        first.refresh_from_db()
        second.refresh_from_db()
        pool.refresh_from_db()
        self.assertEqual(first.status, RideRequest.Status.COMPLETED)
        self.assertEqual(memberships[0].payment_status, 'PAID')
        self.assertEqual(memberships[0].paid_by_driver_id, driver.pk)
        self.assertEqual(second.status, RideRequest.Status.CANCELLED)
        self.assertIsNotNone(memberships[1].closed_at)
        self.assertEqual(pool.seats_taken, 0)
        self.assertEqual(len(outcomes), 2)
