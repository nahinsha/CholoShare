from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import UserAccount
from rides.models import RideRequest, ServiceArea


@override_settings(CHOLOSHARE_MATCHING_PHASE='PHASE2')
class RideSubmissionApiTests(TestCase):
    def setUp(self):
        self.passenger = UserAccount.objects.create_user(
            phone='+8801800198765',
            full_name='Ride Submission Test',
            password='local-ride-submission-Test-88!',
            role=UserAccount.Role.PASSENGER,
            gender=UserAccount.Gender.FEMALE,
            phone_verified_at=timezone.now(),
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.passenger)
        self.payload = {
            'pickup': {
                'latitude': 23.8759,
                'longitude': 90.3795,
                'address': 'Uttara, Dhaka',
            },
            'destination': {
                'latitude': 23.7937,
                'longitude': 90.4066,
                'address': 'Banani, Dhaka',
            },
            'seats': 2,
            'vehicle_preference': 'PRIVATE_CAR',
            'ac_preference': 'AC',
            'pool_preference': 'ANY',
            'payment_method': 'BKASH',
            'share_phone': True,
        }

    def test_valid_service_area_allows_existing_ride_creation_flow(self):
        ServiceArea.objects.create(
            pk=1,
            geometry={
                'type': 'Polygon',
                'coordinates': [[
                    [90.0, 23.5], [91.0, 23.5], [91.0, 24.2],
                    [90.0, 24.2], [90.0, 23.5],
                ]],
            },
            updated_by=self.passenger,
        )
        route_data = {
            'distance_m': 13_711,
            'duration_s': 1_800,
            'geometry': {
                'type': 'LineString',
                'coordinates': [[90.3795, 23.8759], [90.4066, 23.7937]],
            },
            'legs': [],
        }

        with patch('rides.creation.routed_trip', return_value=route_data) as route:
            response = self.client.post('/api/v1/rides/', self.payload, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        ride = RideRequest.objects.get(pk=response.data['data']['id'])
        self.assertEqual(ride.status, RideRequest.Status.REQUESTED)
        self.assertEqual(ride.distance_m, 13_711)
        self.assertEqual(ride.seats, 2)
        self.assertEqual(ride.vehicle_preference, 'PRIVATE_CAR')
        self.assertEqual(ride.ac_preference, 'AC')
        self.assertEqual(ride.payment_method, 'BKASH')
        self.assertTrue(ride.share_phone)
        route.assert_called_once()

    def test_missing_service_area_returns_clear_error_without_creating_ride(self):
        with patch('rides.creation.routed_trip') as route:
            response = self.client.post('/api/v1/rides/', self.payload, format='json')

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data['error']['message'], 'The Phase 2 service area is not configured.')
        self.assertEqual(RideRequest.objects.count(), 0)
        route.assert_not_called()
