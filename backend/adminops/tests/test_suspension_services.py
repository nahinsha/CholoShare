from django.db import connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from accounts.models import DriverProfile, UserAccount
from adminops.models import AdminAuditLog
from adminops.services import suspend_user, suspend_vehicle
from notifications.models import Notification
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from vehicles.models import Vehicle


class AdminSuspensionServiceTests(TransactionTestCase):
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
            self.assertTrue(cursor.fetchone()[0].startswith('16'), 'Admin tests require PostgreSQL 16')

        self.admin = self.make_admin(1)
        self.other_admin = self.make_admin(2)

    def make_admin(self, suffix):
        return UserAccount.objects.create_superuser(
            phone=f'+8801700098{suffix:04d}',
            full_name=f'Suspension Admin {suffix}',
            password='local-only-suspension-Admin-Password-72!',
        )

    def make_user(self, suffix, role):
        return UserAccount.objects.create_user(
            phone=f'+8801700097{suffix:04d}',
            full_name=f'Suspension {role} {suffix}',
            password='local-only-suspension-User-Password-72!',
            role=role,
            gender=UserAccount.Gender.FEMALE,
            phone_verified_at=timezone.now(),
        )

    def make_driver_and_vehicle(self, suffix, *, online=True):
        driver = self.make_user(suffix, UserAccount.Role.DRIVER)
        profile = DriverProfile.objects.create(user=driver, is_online=online)
        vehicle = Vehicle.objects.create(
            driver=driver,
            vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name=f'Suspension vehicle {suffix}',
            ac_type=Vehicle.ACType.AC,
            capacity=3,
        )
        return driver, profile, vehicle

    def make_requested_ride(self, passenger, suffix):
        with transaction.atomic():
            ride = RideRequest.objects.create(
                passenger=passenger,
                status=RideRequest.Status.REQUESTED,
                seats=1,
                pickup_lat='23.780000',
                pickup_lng='90.410000',
                dest_lat='23.790000',
                dest_lng='90.420000',
                pickup_address=f'Pickup {suffix}',
                destination_address=f'Destination {suffix}',
                distance_m=2000,
                vehicle_preference='PRIVATE_CAR',
                ac_preference='AC',
                pool_preference='ANY',
                payment_method='CASH',
            )
            RideStatusHistory.objects.create(
                ride_request=ride,
                from_status=None,
                to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.PASSENGER,
                changed_by=passenger,
            )
        return ride

    def make_open_pool(self, driver, vehicle, passengers):
        rides = [self.make_requested_ride(passenger, n) for n, passenger in enumerate(passengers, 1)]
        with transaction.atomic():
            pool = Pool.objects.create(
                vehicle_id=vehicle.pk,
                driver_id=driver.pk,
                status=Pool.Status.OPEN,
                capacity_snapshot=vehicle.capacity,
                seats_taken=len(rides),
            )
            memberships = []
            for ride in rides:
                ride.status = RideRequest.Status.MATCHED
                ride.save(update_fields=['status'])
                RideStatusHistory.objects.create(
                    ride_request=ride,
                    pool_id=pool.pk,
                    from_status=RideRequest.Status.REQUESTED,
                    to_status=RideRequest.Status.MATCHED,
                    actor_type=RideStatusHistory.ActorType.SYSTEM,
                    changed_by=None,
                )
                memberships.append(PoolMembership.objects.create(
                    pool=pool,
                    ride_request=ride,
                    seats=1,
                    subtotal_poisha=6000,
                    discount_poisha=1200 if len(rides) >= 2 else 0,
                    final_poisha=4800 if len(rides) >= 2 else 6000,
                ))
        return pool, rides, memberships

    def test_passenger_suspension_cancels_own_membership_and_preserves_pool_accounting(self):
        driver, _, vehicle = self.make_driver_and_vehicle(10)
        passenger = self.make_user(11, UserAccount.Role.PASSENGER)
        co_passenger = self.make_user(12, UserAccount.Role.PASSENGER)
        pool, rides, memberships = self.make_open_pool(driver, vehicle, [passenger, co_passenger])

        suspended, outcome = suspend_user(passenger.pk, admin=self.admin, reason='Passenger safety review')

        self.assertEqual(outcome, 'OK')
        self.assertEqual(suspended.pk, passenger.pk)
        passenger.refresh_from_db()
        pool.refresh_from_db()
        for ride in rides:
            ride.refresh_from_db()
        for membership in memberships:
            membership.refresh_from_db()

        self.assertIsNotNone(passenger.suspended_at)
        self.assertEqual(rides[0].status, RideRequest.Status.CANCELLED)
        self.assertIsNotNone(rides[0].ended_at)
        self.assertEqual(rides[1].status, RideRequest.Status.MATCHED)
        self.assertEqual(memberships[0].close_reason, PoolMembership.CloseReason.CANCELLED)
        self.assertIsNotNone(memberships[0].closed_at)
        self.assertIsNone(memberships[1].closed_at)
        self.assertEqual(pool.status, Pool.Status.OPEN)
        self.assertEqual(pool.seats_taken, 1)
        self.assertEqual(
            pool.seats_taken,
            sum(item.seats for item in PoolMembership.objects.filter(pool=pool, closed_at__isnull=True)),
        )
        memberships[1].refresh_from_db()
        self.assertEqual(memberships[1].subtotal_poisha, 6000)
        self.assertEqual(memberships[1].discount_poisha, 0)
        self.assertEqual(memberships[1].final_poisha, 6000)

        history = RideStatusHistory.objects.get(
            ride_request=rides[0], from_status=RideRequest.Status.MATCHED,
            to_status=RideRequest.Status.CANCELLED,
        )
        self.assertEqual(history.actor_type, RideStatusHistory.ActorType.ADMIN)
        self.assertEqual(history.changed_by_id, self.admin.pk)
        self.assertEqual(history.reason, 'passenger suspended')
        audit = AdminAuditLog.objects.get(
            action=AdminAuditLog.Action.USER_SUSPEND,
            target_type=AdminAuditLog.TargetType.USER,
            target_id=passenger.pk,
        )
        self.assertEqual(audit.admin_id, self.admin.pk)
        self.assertEqual(audit.reason, 'Passenger safety review')
        self.assertEqual(audit.metadata['affected_pool_ids'], [str(pool.pk)])
        self.assertEqual(audit.metadata['previous_ride_statuses'], [
            {'ride_id': str(rides[0].pk), 'status': RideRequest.Status.MATCHED},
        ])

    def test_driver_suspension_unassigns_pools_and_audits_service_effects(self):
        driver, profile, vehicle = self.make_driver_and_vehicle(20)
        passengers = [self.make_user(21, UserAccount.Role.PASSENGER), self.make_user(22, UserAccount.Role.PASSENGER)]
        pool, rides, memberships = self.make_open_pool(driver, vehicle, passengers)

        suspended, outcome = suspend_user(driver.pk, admin=self.admin, reason='Driver safety review')

        self.assertEqual(outcome, 'OK')
        self.assertEqual(suspended.pk, driver.pk)
        driver.refresh_from_db()
        profile.refresh_from_db()
        pool.refresh_from_db()
        self.assertIsNotNone(driver.suspended_at)
        self.assertFalse(profile.is_online)
        self.assertEqual(pool.status, Pool.Status.UNASSIGNED)
        self.assertEqual(pool.closed_by_type, Pool.CloserType.ADMIN)
        self.assertEqual(pool.closed_by_user_id, self.admin.pk)
        self.assertEqual(pool.closed_reason, 'Driver safety review')
        self.assertIsNotNone(pool.closed_at)
        self.assertEqual(pool.seats_taken, 0)

        for ride, membership, passenger in zip(rides, memberships, passengers):
            ride.refresh_from_db()
            membership.refresh_from_db()
            self.assertEqual(ride.status, RideRequest.Status.REQUESTED)
            self.assertEqual(ride.queued_at, pool.closed_at)
            self.assertEqual(membership.close_reason, PoolMembership.CloseReason.UNASSIGNED)
            self.assertIsNotNone(membership.closed_at)
            self.assertEqual(RideStatusHistory.objects.filter(
                ride_request=ride,
                from_status=RideRequest.Status.MATCHED,
                to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.ADMIN,
                changed_by=self.admin,
                reason='Driver safety review',
            ).count(), 1)
            self.assertEqual(Notification.objects.filter(
                recipient=passenger,
                type=Notification.Type.PASSENGER_DRIVER_UNAVAILABLE,
                ride_request=ride,
            ).count(), 1)
        self.assertFalse(PoolMembership.objects.filter(pool=pool, closed_at__isnull=True).exists())
        self.assertEqual(pool.seats_taken, 0)

        audit = AdminAuditLog.objects.get(
            action=AdminAuditLog.Action.USER_SUSPEND,
            target_type=AdminAuditLog.TargetType.USER,
            target_id=driver.pk,
        )
        self.assertEqual(audit.admin_id, self.admin.pk)
        self.assertEqual(audit.reason, 'Driver safety review')
        self.assertEqual(audit.metadata['affected_pool_ids'], [str(pool.pk)])
        self.assertEqual(audit.metadata['previous_ride_statuses'], [
            {'ride_id': str(ride.pk), 'status': RideRequest.Status.MATCHED} for ride in rides
        ])

    def test_vehicle_suspension_unassigns_pool_and_audits_service_effects(self):
        driver, profile, vehicle = self.make_driver_and_vehicle(30)
        passengers = [self.make_user(31, UserAccount.Role.PASSENGER), self.make_user(32, UserAccount.Role.PASSENGER)]
        pool, rides, memberships = self.make_open_pool(driver, vehicle, passengers)

        suspended, outcome = suspend_vehicle(vehicle.pk, admin=self.admin, reason='Vehicle inspection')

        self.assertEqual(outcome, 'OK')
        self.assertEqual(suspended.pk, vehicle.pk)
        vehicle.refresh_from_db()
        driver.refresh_from_db()
        profile.refresh_from_db()
        pool.refresh_from_db()
        self.assertEqual(vehicle.status, Vehicle.Status.SUSPENDED)
        self.assertIsNotNone(vehicle.status_changed_at)
        self.assertIsNone(driver.suspended_at)
        self.assertFalse(profile.is_online)
        self.assertEqual(pool.status, Pool.Status.UNASSIGNED)
        self.assertEqual(pool.closed_by_type, Pool.CloserType.ADMIN)
        self.assertEqual(pool.closed_by_user_id, self.admin.pk)
        self.assertEqual(pool.closed_reason, 'Vehicle inspection')
        self.assertIsNotNone(pool.closed_at)
        self.assertEqual(pool.seats_taken, 0)

        for ride, membership in zip(rides, memberships):
            ride.refresh_from_db()
            membership.refresh_from_db()
            self.assertEqual(ride.status, RideRequest.Status.REQUESTED)
            self.assertEqual(ride.queued_at, pool.closed_at)
            self.assertEqual(membership.close_reason, PoolMembership.CloseReason.UNASSIGNED)
            self.assertIsNotNone(membership.closed_at)
            self.assertEqual(RideStatusHistory.objects.filter(
                ride_request=ride,
                from_status=RideRequest.Status.MATCHED,
                to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.ADMIN,
                changed_by=self.admin,
                reason='Vehicle inspection',
            ).count(), 1)
        self.assertEqual(
            pool.seats_taken,
            sum(item.seats for item in PoolMembership.objects.filter(pool=pool, closed_at__isnull=True)),
        )
        self.assertFalse(PoolMembership.objects.filter(pool=pool, closed_at__isnull=True).exists())

        audit = AdminAuditLog.objects.get(
            action=AdminAuditLog.Action.VEHICLE_SUSPEND,
            target_type=AdminAuditLog.TargetType.VEHICLE,
            target_id=vehicle.pk,
        )
        self.assertEqual(audit.admin_id, self.admin.pk)
        self.assertEqual(audit.reason, 'Vehicle inspection')
        self.assertEqual(audit.metadata['affected_pool_ids'], [str(pool.pk)])
        self.assertEqual(audit.metadata['previous_ride_statuses'], [
            {'ride_id': str(ride.pk), 'status': RideRequest.Status.MATCHED} for ride in rides
        ])

    def test_passenger_suspension_replay_is_same_admin_only_and_does_not_duplicate_audit(self):
        passenger = self.make_user(41, UserAccount.Role.PASSENGER)

        first, first_outcome = suspend_user(passenger.pk, admin=self.admin, reason='Review')
        suspended_at = first.suspended_at
        replay, replay_outcome = suspend_user(passenger.pk, admin=self.admin, reason='Replay reason')
        conflict, conflict_outcome = suspend_user(passenger.pk, admin=self.other_admin, reason='Other review')

        self.assertEqual(first_outcome, 'OK')
        self.assertEqual(replay_outcome, 'REPLAY')
        self.assertEqual(conflict_outcome, 'CONFLICT')
        self.assertEqual(replay.pk, passenger.pk)
        self.assertEqual(conflict.pk, passenger.pk)
        passenger.refresh_from_db()
        self.assertEqual(passenger.suspended_at, suspended_at)
        audits = AdminAuditLog.objects.filter(
            action=AdminAuditLog.Action.USER_SUSPEND,
            target_type=AdminAuditLog.TargetType.USER,
            target_id=passenger.pk,
        )
        self.assertEqual(audits.count(), 1)
        self.assertEqual(audits.get().admin_id, self.admin.pk)
        self.assertEqual(audits.get().reason, 'Review')

    def test_driver_suspension_replay_is_same_admin_only_and_does_not_duplicate_audit(self):
        driver, _, _ = self.make_driver_and_vehicle(42, online=False)

        first, first_outcome = suspend_user(driver.pk, admin=self.admin, reason='Review')
        suspended_at = first.suspended_at
        replay, replay_outcome = suspend_user(driver.pk, admin=self.admin, reason='Replay reason')
        conflict, conflict_outcome = suspend_user(driver.pk, admin=self.other_admin, reason='Other review')

        self.assertEqual(first_outcome, 'OK')
        self.assertEqual(replay_outcome, 'REPLAY')
        self.assertEqual(conflict_outcome, 'CONFLICT')
        self.assertEqual(replay.pk, driver.pk)
        self.assertEqual(conflict.pk, driver.pk)
        driver.refresh_from_db()
        self.assertEqual(driver.suspended_at, suspended_at)
        audits = AdminAuditLog.objects.filter(
            action=AdminAuditLog.Action.USER_SUSPEND,
            target_type=AdminAuditLog.TargetType.USER,
            target_id=driver.pk,
        )
        self.assertEqual(audits.count(), 1)
        self.assertEqual(audits.get().admin_id, self.admin.pk)
        self.assertEqual(audits.get().reason, 'Review')

    def test_vehicle_suspension_replay_is_same_admin_only_and_does_not_duplicate_audit(self):
        _, _, vehicle = self.make_driver_and_vehicle(43, online=False)

        first, first_outcome = suspend_vehicle(vehicle.pk, admin=self.admin, reason='Review')
        status_changed_at = first.status_changed_at
        replay, replay_outcome = suspend_vehicle(vehicle.pk, admin=self.admin, reason='Replay reason')
        conflict, conflict_outcome = suspend_vehicle(vehicle.pk, admin=self.other_admin, reason='Other review')

        self.assertEqual(first_outcome, 'OK')
        self.assertEqual(replay_outcome, 'REPLAY')
        self.assertEqual(conflict_outcome, 'CONFLICT')
        self.assertEqual(replay.pk, vehicle.pk)
        self.assertEqual(conflict.pk, vehicle.pk)
        vehicle.refresh_from_db()
        self.assertEqual(vehicle.status_changed_at, status_changed_at)
        audits = AdminAuditLog.objects.filter(
            action=AdminAuditLog.Action.VEHICLE_SUSPEND,
            target_type=AdminAuditLog.TargetType.VEHICLE,
            target_id=vehicle.pk,
        )
        self.assertEqual(audits.count(), 1)
        self.assertEqual(audits.get().admin_id, self.admin.pk)
        self.assertEqual(audits.get().reason, 'Review')
