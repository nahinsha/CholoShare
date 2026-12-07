import json

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import UserAccount


class ZoneMetadataB7ApiTests(TestCase):
    def setUp(self):
        self.passenger = UserAccount.objects.create_user(
            phone='+8801700099001', full_name='Zone metadata Passenger',
            password='zone-metadata-password-93!',
            role=UserAccount.Role.PASSENGER,
            gender=UserAccount.Gender.FEMALE,
            phone_verified_at=timezone.now(),
        )
        self.client = APIClient()
        self.client.force_authenticate(self.passenger)

    @override_settings(PHASE1_ZONE_CENTERS_JSON=json.dumps({
        '0': {'latitude': 23.7801, 'longitude': 90.4101},
        '1': {'latitude': 23.7901, 'longitude': 90.4201},
        '2': {'latitude': 23.8001, 'longitude': 90.4301},
    }))
    def test_zone_metadata_returns_configured_centers_and_snap_limit(self):
        response = self.client.get('/api/v1/locations/zones/')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['data']['maximum_snap_distance_metres'], 750)
        self.assertEqual(
            [zone['id'] for zone in response.data['data']['zones']], [0, 1, 2],
        )
        self.assertEqual(
            response.data['data']['zones'][0],
            {'id': 0, 'latitude': 23.7801, 'longitude': 90.4101},
        )

    @override_settings(PHASE1_ZONE_CENTERS_JSON='')
    def test_zone_metadata_returns_service_unavailable_without_configuration(self):
        response = self.client.get('/api/v1/locations/zones/')

        self.assertEqual(response.status_code, 503, response.data)
