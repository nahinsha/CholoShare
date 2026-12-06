from django.conf import settings
from django.db import connection, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import UserAccount
from api.tokens import issue_session
from rides.models import RideRequest, RideStatusHistory


class AccessModeB7ApiTests(TestCase):
    def setUp(self):
        self.full = self.user(1)
        self.trip = self.user(2)
        self.restore = self.user(3)
        self.driver = self.user(4, UserAccount.Role.DRIVER)
        self.trip.suspended_at = timezone.now()
        self.trip.save(update_fields=['suspended_at'])
        self.restore.status = UserAccount.Status.DELETION_PENDING
        self.restore.deletion_requested_at = timezone.now()
        self.restore.save(update_fields=['status', 'deletion_requested_at'])
        self.trip_ride = self.started_ride(self.trip, self.driver)

    @staticmethod
    def user(suffix, role=UserAccount.Role.PASSENGER):
        return UserAccount.objects.create_user(
            phone=f'+880170003{suffix:04d}', full_name=f'Access mode B7 {suffix}',
            password='local-access-mode-B7-password-82!', role=role,
            gender=UserAccount.Gender.FEMALE, phone_verified_at=timezone.now(),
        )

    @staticmethod
    def started_ride(passenger, driver):
        with transaction.atomic():
            ride = RideRequest.objects.create(
                passenger=passenger, status=RideRequest.Status.REQUESTED, seats=1,
                pickup_zone=1, destination_zone=2,
                pickup_lat='23.780000', pickup_lng='90.410000',
                dest_lat='23.790000', dest_lng='90.420000',
                pickup_address='Access mode pickup',
                destination_address='Access mode destination',
                distance_m=2000, vehicle_preference='PRIVATE_CAR', ac_preference='AC',
                pool_preference='ANY', payment_method='CASH',
            )
            RideStatusHistory.objects.create(
                ride_request=ride, from_status=None, to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.PASSENGER, changed_by=passenger,
            )
            previous = RideRequest.Status.REQUESTED
            for status in (
                RideRequest.Status.MATCHED, RideRequest.Status.ACCEPTED,
                RideRequest.Status.DRIVER_ARRIVED, RideRequest.Status.STARTED,
            ):
                ride.status = status
                ride.save(update_fields=['status'])
                RideStatusHistory.objects.create(
                    ride_request=ride, from_status=previous, to_status=status,
                    actor_type=(
                        RideStatusHistory.ActorType.SYSTEM
                        if status == RideRequest.Status.MATCHED
                        else RideStatusHistory.ActorType.DRIVER
                    ),
                    changed_by=(None if status == RideRequest.Status.MATCHED else driver),
                )
                previous = status
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')
        return ride

    def refresh_access(self, user):
        access, refresh = issue_session(user)
        client = APIClient(enforce_csrf_checks=True)
        client.get('/api/v1/auth/login/', secure=True)
        csrf = client.cookies['csrftoken'].value
        client.cookies[settings.REFRESH_COOKIE_NAME] = refresh
        response = client.post(
            '/api/v1/auth/refresh/', secure=True,
            HTTP_X_CSRFTOKEN=csrf,
            HTTP_REFERER='https://testserver/api/v1/auth/refresh/',
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.data['data']['access_token']

    def test_full_trip_resolution_and_restore_only_access_intersections_survive_refresh(self):
        full = self.refresh_access(self.full)
        trip = self.refresh_access(self.trip)
        restore = self.refresh_access(self.restore)

        full_client = APIClient()
        full_client.credentials(HTTP_AUTHORIZATION=f'Bearer {full}')
        trip_client = APIClient()
        trip_client.credentials(HTTP_AUTHORIZATION=f'Bearer {trip}')
        restore_client = APIClient()
        restore_client.credentials(HTTP_AUTHORIZATION=f'Bearer {restore}')

        self.assertEqual(full_client.get('/api/v1/auth/me/').status_code, 200)
        self.assertEqual(full_client.get('/api/v1/rides/').status_code, 200)
        self.assertEqual(trip_client.get('/api/v1/auth/me/').status_code, 200)
        trip_rides = trip_client.get('/api/v1/rides/')
        self.assertEqual(trip_rides.status_code, 200, trip_rides.data)
        self.assertEqual([row['id'] for row in trip_rides.data['data']], [str(self.trip_ride.pk)])
        self.assertEqual(trip_client.get('/api/v1/notifications/').status_code, 403)
        self.assertEqual(restore_client.get('/api/v1/auth/me/').status_code, 200)
        self.assertEqual(restore_client.get('/api/v1/rides/').status_code, 403)
        self.assertEqual(restore_client.get('/api/v1/notifications/').status_code, 403)
