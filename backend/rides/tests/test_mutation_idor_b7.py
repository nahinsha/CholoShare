from django.db import connection, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import DriverProfile, UserAccount
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from vehicles.models import Vehicle


class RideMutationIdorB7Tests(TestCase):
    def setUp(self):
        self.driver = self.user(1, UserAccount.Role.DRIVER)
        self.foreign_driver = self.user(2, UserAccount.Role.DRIVER)
        self.passenger = self.user(3, UserAccount.Role.PASSENGER)
        self.foreign_passenger = self.user(4, UserAccount.Role.PASSENGER)
        self.vehicle = Vehicle.objects.create(
            driver=self.driver, vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='IDOR B7 vehicle', ac_type=Vehicle.ACType.AC, capacity=3,
        )
        DriverProfile.objects.create(user=self.driver, is_online=True)
        with transaction.atomic():
            self.ride = RideRequest.objects.create(
                passenger=self.passenger, status=RideRequest.Status.REQUESTED, seats=1,
                pickup_zone=1, destination_zone=2,
                pickup_lat='23.780000', pickup_lng='90.410000',
                dest_lat='23.790000', dest_lng='90.420000',
                pickup_address='IDOR pickup', destination_address='IDOR destination',
                distance_m=2000, vehicle_preference='PRIVATE_CAR', ac_preference='AC',
                pool_preference='ANY', payment_method='CASH',
            )
            RideStatusHistory.objects.create(
                ride_request=self.ride, from_status=None, to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.PASSENGER, changed_by=self.passenger,
            )
            self.pool = Pool.objects.create(
                vehicle_id=self.vehicle.pk, driver_id=self.driver.pk,
                status=Pool.Status.OPEN, capacity_snapshot=3, seats_taken=1,
            )
            self.ride.status = RideRequest.Status.MATCHED
            self.ride.save(update_fields=['status'])
            RideStatusHistory.objects.create(
                ride_request=self.ride, pool=self.pool,
                from_status=RideRequest.Status.REQUESTED, to_status=RideRequest.Status.MATCHED,
                actor_type=RideStatusHistory.ActorType.SYSTEM,
            )
            self.membership = PoolMembership.objects.create(
                pool=self.pool, ride_request=self.ride, seats=1,
                subtotal_poisha=6000, discount_poisha=0, final_poisha=6000,
            )
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')

    @staticmethod
    def user(suffix, role):
        user = UserAccount.objects.create_user(
            phone=f'+880170002{suffix:04d}', full_name=f'IDOR B7 {role} {suffix}',
            password='local-idor-B7-password-82!', role=role,
            gender=UserAccount.Gender.FEMALE, phone_verified_at=timezone.now(),
        )
        return user

    @staticmethod
    def client_for(user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def test_foreign_passenger_and_driver_cannot_cancel_or_accept_foreign_resources(self):
        history_count = RideStatusHistory.objects.filter(ride_request=self.ride).count()
        passenger_cancel = self.client_for(self.foreign_passenger).post(
            f'/api/v1/rides/{self.ride.pk}/cancel/', {}, format='json',
        )
        driver_cancel = self.client_for(self.driver).post(
            f'/api/v1/rides/{self.ride.pk}/cancel/', {}, format='json',
        )
        foreign_accept = self.client_for(self.foreign_driver).post(
            f'/api/v1/pools/{self.pool.pk}/accept/', {}, format='json',
        )

        self.assertEqual(passenger_cancel.status_code, 404, passenger_cancel.data)
        self.assertEqual(driver_cancel.status_code, 403, driver_cancel.data)
        self.assertEqual(foreign_accept.status_code, 404, foreign_accept.data)
        self.ride.refresh_from_db()
        self.pool.refresh_from_db()
        self.membership.refresh_from_db()
        self.assertEqual(self.ride.status, RideRequest.Status.MATCHED)
        self.assertEqual(self.pool.status, Pool.Status.OPEN)
        self.assertIsNone(self.membership.closed_at)
        self.assertEqual(RideStatusHistory.objects.filter(ride_request=self.ride).count(), history_count)
