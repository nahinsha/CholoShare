from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from accounts.models import UserAccount
from api.permissions import FULL
from locations.api import LocationSearchView


class BangladeshLocationSearchTests(SimpleTestCase):
    def test_search_restricts_all_ride_location_queries_to_bangladesh(self):
        user = SimpleNamespace(
            is_authenticated=True,
            role=UserAccount.Role.PASSENGER,
        )
        factory = APIRequestFactory()

        with (
            patch('api.permissions.access_mode', return_value=FULL),
            patch('locations.api.cache.get', return_value=None),
            patch('locations.api.cache.set') as cache_set,
            patch('locations.api._get_json', return_value=[{
                'display_name': 'Test location, Dhaka, Bangladesh',
                'lat': '23.7800',
                'lon': '90.4100',
            }]) as provider_search,
        ):
            for query in ('Uttara', 'Banani', 'Mirpur', 'Dhanmondi'):
                with self.subTest(query=query):
                    request = factory.get('/api/v1/locations/search/', {'q': query})
                    force_authenticate(request, user=user)

                    response = LocationSearchView.as_view()(request)

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data['data'][0]['label'], 'Test location, Dhaka, Bangladesh')
                    self.assertEqual(response.data['data'][0]['latitude'], 23.78)
                    self.assertEqual(response.data['data'][0]['longitude'], 90.41)
                    provider_search.assert_called_with('NOMINATIM', 'search', {
                        'q': query,
                        'format': 'jsonv2',
                        'countrycodes': 'bd',
                    })

        self.assertEqual(provider_search.call_count, 4)
        self.assertEqual(cache_set.call_count, 4)
        self.assertEqual(
            [call.args[0] for call in cache_set.call_args_list],
            [f'choloshares:nominatim:search:countrycodes:bd:{query.casefold()}'
             for query in ('Uttara', 'Banani', 'Mirpur', 'Dhanmondi')],
        )
