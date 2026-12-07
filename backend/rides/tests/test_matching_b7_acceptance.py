from django.db import DatabaseError, connection, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from unittest.mock import patch
from rest_framework.test import APIClient

from accounts.models import DriverProfile, UserAccount
from notifications.models import Notification
from rides.matching import match_ride
from rides.geo import _zone_centers
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory, ServiceArea
from rides.services import accept_pool
from vehicles.models import Vehicle


class MatchingB7AcceptanceTests(TestCase):
    def setUp(self):
        self.driver = self.user(1, UserAccount.Role.DRIVER)
        self.passenger = self.user(2, UserAccount.Role.PASSENGER)
        self.co_passenger = self.user(3, UserAccount.Role.PASSENGER)
        self.vehicle = Vehicle.objects.create(
            driver=self.driver, vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Matching B7 vehicle', ac_type=Vehicle.ACType.AC, capacity=3,
        )
        DriverProfile.objects.create(
            user=self.driver,
            is_online=True,
            online_snapshot_lat='23.780000',
            online_snapshot_lng='90.410000',
            online_snapshot_at=timezone.now(),
        )

    @staticmethod
    def user(suffix, role):
        return UserAccount.objects.create_user(
            phone=f'+880170005{suffix:04d}', full_name=f'Matching B7 {role} {suffix}',
            password='local-matching-B7-password-82!', role=role,
            gender=UserAccount.Gender.FEMALE, phone_verified_at=timezone.now(),
        )

    @staticmethod
    def waiting_ride(passenger, suffix):
        stamp = timezone.now()
        with transaction.atomic():
            ride = RideRequest.objects.create(
                passenger=passenger, status=RideRequest.Status.REQUESTED, seats=1,
                pickup_zone=1, destination_zone=2,
                pickup_lat='23.780000', pickup_lng='90.410000',
                dest_lat='23.790000', dest_lng='90.420000',
                route_geometry={'type': 'LineString', 'coordinates': [[90.410000, 23.780000], [90.420000, 23.790000]]},
                pickup_address=f'Matching pickup {suffix}',
                destination_address=f'Matching destination {suffix}', distance_m=2000,
                vehicle_preference='PRIVATE_CAR', ac_preference='AC',
                pool_preference='ANY', payment_method='CASH',
                requested_at=stamp, queued_at=stamp,
            )
            RideStatusHistory.objects.create(
                ride_request=ride, from_status=None, to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.PASSENGER, changed_by=passenger,
            )
        return ride

    def test_matching_and_acceptance_preserve_accepted_fare_snapshots_and_notification_visibility(self):
        first = self.waiting_ride(self.passenger, 1)
        second = self.waiting_ride(self.co_passenger, 2)

        pool_id = match_ride(first.pk)
        self.assertIsNotNone(pool_id)
        mock_route = {
            'distance_m': 2000,
            'duration_s': 300,
            'geometry': {
                'type': 'LineString',
                'coordinates': [[90.410000, 23.780000], [90.420000, 23.790000]],
            },
            'legs': [{'distance': 500, 'duration': 75}] * 3,
        }
        with patch('rides.phase2.route', return_value=mock_route):
            self.assertEqual(match_ride(second.pk), pool_id)
        pool = Pool.objects.get(pk=pool_id)
        memberships = list(PoolMembership.objects.filter(pool=pool).order_by('ride_request_id'))
        self.assertEqual(len(memberships), 2)
        for membership in memberships:
            self.assertEqual(
                (membership.subtotal_poisha, membership.discount_poisha, membership.final_poisha),
                (6000, 1200, 4800),
            )

        with connection.cursor() as cursor:
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
            cursor.execute('SET CONSTRAINTS ALL DEFERRED')
        accepted, outcome = accept_pool(pool.pk, self.driver.pk)
        self.assertEqual(outcome, 'OK')
        self.assertEqual(accepted.status, Pool.Status.ACCEPTED)
        for membership in memberships:
            membership.refresh_from_db()
            membership.ride_request.refresh_from_db()
            self.assertEqual(
                (membership.subtotal_poisha, membership.discount_poisha, membership.final_poisha),
                (6000, 1200, 4800),
            )
            self.assertEqual(membership.ride_request.status, RideRequest.Status.ACCEPTED)

        assigned = Notification.objects.get(
            recipient=self.driver, type=Notification.Type.DRIVER_POOL_ASSIGNED, pool_id=pool.pk,
        )
        self.assertIsNone(assigned.ride_request_id)
        driver_client = APIClient()
        driver_client.force_authenticate(self.driver)
        passenger_client = APIClient()
        passenger_client.force_authenticate(self.passenger)
        driver_notifications = driver_client.get('/api/v1/notifications/')
        passenger_notifications = passenger_client.get('/api/v1/notifications/')
        self.assertEqual(driver_notifications.status_code, 200, driver_notifications.data)
        self.assertEqual(passenger_notifications.status_code, 200, passenger_notifications.data)
        self.assertEqual([row['id'] for row in driver_notifications.data['data']], [str(assigned.pk)])
        self.assertEqual(passenger_notifications.data['data'], [])


    def test_matching_notification_failure_rolls_back_production_assignment_workflow(self):
        passenger = self.user(4, UserAccount.Role.PASSENGER)
        ride = self.waiting_ride(passenger, 4)

        class FailAssignmentNotification:
            def __call__(self, execute, sql, params, many, context):
                if 'insert into "notification"' in sql.lower():
                    raise DatabaseError('forced notification insert failure')
                return execute(sql, params, many, context)

        with self.assertRaises(DatabaseError):
            with connection.execute_wrapper(FailAssignmentNotification()):
                match_ride(ride.pk)

        ride.refresh_from_db()
        self.assertEqual(ride.status, RideRequest.Status.REQUESTED)
        self.assertFalse(PoolMembership.objects.filter(ride_request=ride).exists())
        self.assertFalse(Pool.objects.filter(vehicle_id=self.vehicle.pk).exists())
        self.assertFalse(Notification.objects.filter(recipient=self.driver).exists())


class RideCreationHistoryB7AcceptanceTests(TransactionTestCase):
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

    def test_real_ride_creation_records_initial_history_before_matching(self):
        centers = _zone_centers()
        driver = self.user(1, UserAccount.Role.DRIVER)
        passenger = self.user(2, UserAccount.Role.PASSENGER)

        ServiceArea.objects.create(
            id=1,
            geometry={
                'type': 'Polygon',
                'coordinates': [[
                    [90.39, 23.77], [90.43, 23.77],
                    [90.43, 23.80], [90.39, 23.80],
                    [90.39, 23.77],
                ]],
            },
            updated_by=passenger,
        )

        vehicle = Vehicle.objects.create(
            driver=driver, vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Ride creation history vehicle', ac_type=Vehicle.ACType.AC, capacity=3,
        )
        DriverProfile.objects.create(
            user=driver,
            is_online=True,
            online_snapshot_lat=str(centers[0][0]),
            online_snapshot_lng=str(centers[0][1]),
            online_snapshot_at=timezone.now(),
        )

        client = APIClient()
        client.force_authenticate(passenger)

        mock_route = {
            'distance_m': 2000,
            'duration_s': 300,
            'geometry': {
                'type': 'LineString',
                'coordinates': [
                    [centers[0][1], centers[0][0]],
                    [centers[2][1], centers[2][0]],
                ],
            },
            'legs': [{'distance': 2000, 'duration': 300}],
        }

        with patch('rides.creation.routed_trip', return_value=mock_route):
            response = client.post('/api/v1/rides/', {
                'pickup': {'latitude': centers[0][0], 'longitude': centers[0][1], 'address': 'Zone 0'},
                'destination': {'latitude': centers[2][0], 'longitude': centers[2][1], 'address': 'Zone 2'},
                'seats': 1,
                'vehicle_preference': 'ANY',
                'ac_preference': 'NOT_APPLICABLE',
                'pool_preference': 'ANY',
                'payment_method': 'CASH',
                'share_phone': False,
            }, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        ride = RideRequest.objects.get(pk=int(response.data['data']['id']))
        self.assertEqual(ride.passenger_id, passenger.pk)
        self.assertEqual(ride.status, RideRequest.Status.MATCHED)
        self.assertTrue(PoolMembership.objects.filter(ride_request=ride, pool__vehicle_id=vehicle.pk).exists())
        self.assertTrue(RideStatusHistory.objects.filter(
            ride_request=ride, from_status__isnull=True,
            to_status=RideRequest.Status.REQUESTED,
            actor_type=RideStatusHistory.ActorType.PASSENGER,
            changed_by=passenger,
        ).exists())
        self.assertTrue(RideStatusHistory.objects.filter(
            ride_request=ride, from_status=RideRequest.Status.REQUESTED,
            to_status=RideRequest.Status.MATCHED,
            actor_type=RideStatusHistory.ActorType.SYSTEM,
        ).exists())
    @staticmethod
    def user(suffix, role):
        return UserAccount.objects.create_user(
            phone=f'+880170007{suffix:04d}', full_name=f'Ride creation history {role} {suffix}',
            password='local-ride-creation-history-Password-82!', role=role,
            gender=UserAccount.Gender.FEMALE, phone_verified_at=timezone.now(),
        )
