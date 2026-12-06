from django.db import DatabaseError, connection, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import DriverProfile, UserAccount
from notifications.models import Notification
from rides.matching import match_ride
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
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
        DriverProfile.objects.create(user=self.driver, is_online=True)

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
