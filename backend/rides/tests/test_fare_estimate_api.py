from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from accounts.models import UserAccount
from api.permissions import FULL
from rides.api import RideCreateView, RideFareEstimateView
from rides.creation import (
    RideServiceAreaUnavailable, estimate_ride_distance,
)
from rides.phase2 import ServiceAreaUnavailable


class FareEstimateApiTests(SimpleTestCase):
    def test_fare_preview_uses_osrm_without_service_area_validation(self):
        passenger = SimpleNamespace(
            is_authenticated=True,
            role=UserAccount.Role.PASSENGER,
            pk=123,
        )
        payload = {
            'pickup': {'latitude': 23.8759, 'longitude': 90.3795},
            'destination': {'latitude': 23.7937, 'longitude': 90.4066},
        }
        route_data = {
            'distance_m': 15_200,
            'duration_s': 2_400,
            'geometry': {'type': 'LineString', 'coordinates': [[90.3795, 23.8759], [90.4066, 23.7937]]},
        }
        request = APIRequestFactory().post('/api/v1/rides/fare-estimate/', payload, format='json')
        force_authenticate(request, user=passenger)

        with (
            patch('api.permissions.access_mode', return_value=FULL),
            patch('rides.creation.is_phase2', side_effect=AssertionError('Fare preview must not branch on matching phase')),
            patch('rides.creation.validate_point_in_service_area', side_effect=AssertionError('Fare preview must not validate service area')),
            patch('rides.creation.routed_trip', return_value=route_data) as route,
        ):
            response = RideFareEstimateView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data'], {
            'distance_m': 15_200,
            'solo_fare_poisha': 25_800,
            'subtotal_poisha': 25_800,
        })
        route.assert_called_once_with([
            (23.8759, 90.3795),
            (23.7937, 90.4066),
        ])

    def test_ride_distance_still_requires_phase2_service_area(self):
        with (
            patch('rides.creation.is_phase2', return_value=True),
            patch('rides.creation.validate_point_in_service_area', side_effect=ServiceAreaUnavailable),
        ):
            with self.assertRaises(RideServiceAreaUnavailable):
                estimate_ride_distance(
                    pickup={'latitude': 23.8759, 'longitude': 90.3795},
                    destination={'latitude': 23.7937, 'longitude': 90.4066},
                )

    def test_ride_submission_still_returns_service_area_error_when_unconfigured(self):
        passenger = SimpleNamespace(
            is_authenticated=True,
            role=UserAccount.Role.PASSENGER,
            pk=123,
        )
        payload = {
            'pickup': {'latitude': 23.8759, 'longitude': 90.3795},
            'destination': {'latitude': 23.7937, 'longitude': 90.4066},
            'seats': 1,
            'vehicle_preference': 'ANY',
            'ac_preference': 'NOT_APPLICABLE',
            'pool_preference': 'ANY',
            'payment_method': 'CASH',
        }
        request = APIRequestFactory().post('/api/v1/rides/', payload, format='json')
        force_authenticate(request, user=passenger)

        with (
            patch('api.permissions.access_mode', return_value=FULL),
            patch('rides.api.create_ride_request', side_effect=RideServiceAreaUnavailable),
        ):
            response = RideCreateView.as_view()(request)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data['error']['code'], 'SERVICE_UNAVAILABLE')
        self.assertEqual(response.data['error']['message'], 'The Phase 2 service area is not configured.')
