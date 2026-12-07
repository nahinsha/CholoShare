"""Configured, provider-adapted Phase 1 location operations."""

import json
import math
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.cache import cache
from rest_framework.exceptions import NotAuthenticated
from rest_framework.views import APIView

from accounts.models import UserAccount
from api.exceptions import ContractError
from api.permissions import ContractAccessPermission, FULL
from api.responses import success
from rides.geo import MAX_ZONE_SNAP_METRES, ZoneCentersUnavailable, _zone_centers
from rides.phase2 import ServiceAreaUnavailable, active_service_area, is_phase2


SEARCH_CACHE_SECONDS = 24 * 60 * 60
PROVIDER_TIMEOUT_SECONDS = 10


class LocationProviderUnavailable(Exception):
    pass


class InvalidProviderResponse(Exception):
    pass


class LocationProviderRateLimited(LocationProviderUnavailable):
    pass


def _finite_coordinate(value, name, lower, upper):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractError(
            'The request contains invalid coordinates.', code='VALIDATION_ERROR',
            fields={name: ['Must be numeric and within the supported range.']},
        )
    if not math.isfinite(value) or not lower <= value <= upper:
        raise ContractError(
            'The request contains invalid coordinates.', code='VALIDATION_ERROR',
            fields={name: ['Must be numeric and within the supported range.']},
        )
    return float(value)


def _provider_settings(provider):
    prefix = provider.upper()
    base_url = getattr(settings, f'{prefix}_BASE_URL', '')
    user_agent = getattr(settings, 'LOCATION_PROVIDER_USER_AGENT', '')
    interval = getattr(settings, 'LOCATION_PROVIDER_MIN_INTERVAL_SECONDS', None)
    if not settings.DEBUG and not getattr(settings, 'LOCATION_PROVIDER_APPROVED_FOR_PRODUCTION', False):
        raise LocationProviderUnavailable()
    secure_url = isinstance(base_url, str) and base_url.startswith('https://')
    development_url = settings.DEBUG and isinstance(base_url, str) and base_url.startswith('http://')
    if not (secure_url or development_url):
        raise LocationProviderUnavailable()
    if not settings.DEBUG:
        host = urlparse(base_url).hostname
        public_community_hosts = {
            'nominatim.openstreetmap.org',
            'router.project-osrm.org',
        }
        if host in public_community_hosts:
            raise LocationProviderUnavailable()
    if not isinstance(user_agent, str) or not user_agent.strip():
        raise LocationProviderUnavailable()
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or interval <= 0:
        raise LocationProviderUnavailable()
    cache_backend = settings.CACHES.get('default', {}).get('BACKEND', '')
    if not settings.DEBUG and cache_backend.endswith('LocMemCache'):
        # Per-process cache cannot enforce provider policy across app workers.
        raise LocationProviderUnavailable()
    return base_url.rstrip('/') + '/', user_agent.strip(), max(1, math.ceil(interval))


def _rate_gate(provider, interval):
    key = f'choloshares:location-provider:{provider}:next-request'
    now = time.time()
    if not cache.add(key, now, timeout=interval):
        raise LocationProviderRateLimited()


def _get_json(provider, path, params, *, enforce_min_interval=True):
    base_url, user_agent, interval = _provider_settings(provider)
    if enforce_min_interval:
        _rate_gate(provider, interval)
    url = urljoin(base_url, path.lstrip('/')) + '?' + urlencode(params)
    request = Request(url, headers={
        'Accept': 'application/json',
        'User-Agent': user_agent,
    })
    try:
        with urlopen(request, timeout=PROVIDER_TIMEOUT_SECONDS) as response:
            if response.status < 200 or response.status >= 300:
                raise LocationProviderUnavailable()
            raw = response.read()
    except HTTPError as exc:
        if exc.code in {429, 500, 502, 503, 504}:
            raise LocationProviderUnavailable() from exc
        raise InvalidProviderResponse() from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise LocationProviderUnavailable() from exc
    try:
        return json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidProviderResponse() from exc


def _raise_provider_error(exc):
    if isinstance(exc, LocationProviderUnavailable):
        raise ContractError(
            'The location provider is temporarily unavailable.',
            code='PROVIDER_UNAVAILABLE', status_code=503,
        ) from exc
    raise ContractError(
        'The location provider returned an invalid response.',
        code='PROVIDER_INVALID_RESPONSE', status_code=502,
    ) from exc


class LocationView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    allowed_modes = (FULL,)

    def _require_user(self, request):
        if not request.user or not request.user.is_authenticated:
            raise NotAuthenticated()
        return request.user


class ZoneMetadataView(LocationView):
    """Expose the server-configured Phase 1 zone centers to eligible clients."""

    def get(self, request):
        self._require_user(request)
        try:
            centers = _zone_centers()
        except ZoneCentersUnavailable as exc:
            raise ContractError(
                'Phase 1 zone metadata is temporarily unavailable.',
                code='ZONE_METADATA_UNAVAILABLE', status_code=503,
            ) from exc
        return success({
            'zones': [
                {
                    'id': zone_id,
                    'latitude': latitude,
                    'longitude': longitude,
                }
                for zone_id, (latitude, longitude) in sorted(centers.items())
            ],
            'maximum_snap_distance_metres': MAX_ZONE_SNAP_METRES,
        })


class ServiceAreaView(LocationView):
    """Return the configured public service boundary for map guidance."""

    def get(self, request):
        self._require_user(request)
        if not is_phase2():
            try:
                centers = _zone_centers()
            except ZoneCentersUnavailable:
                centers = {}
            return success({
                'phase': 'PHASE1', 'geometry': None,
                'zones': [{'id': key, 'latitude': value[0], 'longitude': value[1]} for key, value in sorted(centers.items())],
                'maximum_snap_distance_metres': MAX_ZONE_SNAP_METRES,
            })
        try:
            area = active_service_area()
        except ServiceAreaUnavailable as exc:
            raise ContractError(
                'The Phase 2 service area is not configured.',
                code='SERVICE_AREA_UNAVAILABLE', status_code=503,
            ) from exc
        from rides.models import ServiceArea
        record = ServiceArea.objects.filter(pk=1).first()
        return success({'phase': 'PHASE2', 'geometry': record.geometry, 'version': record.version})


class LocationSearchView(LocationView):
    def get(self, request):
        self._require_user(request)
        if set(request.query_params) != {'q'} or len(request.query_params.getlist('q')) != 1:
            raise ContractError(
                'The request contains invalid query parameters.', code='VALIDATION_ERROR',
                fields={'q': ['Supply one search query.']},
            )
        query = request.query_params['q']
        if not isinstance(query, str) or not query.strip():
            raise ContractError(
                'The request contains invalid query parameters.', code='VALIDATION_ERROR',
                fields={'q': ['Must be a non-empty string.']},
            )
        normalized = ' '.join(unicodedata.normalize('NFC', query).split()).casefold()
        cache_key = f'choloshares:nominatim:search:countrycodes:bd:{normalized}'
        cached = cache.get(cache_key)
        if cached is not None:
            return success(cached, meta={'next_cursor': None})
        try:
            payload = _get_json('NOMINATIM', 'search', {
                'q': query.strip(),
                'format': 'jsonv2',
                'countrycodes': 'bd',
            })
            if not isinstance(payload, list):
                raise InvalidProviderResponse()
            results = []
            for item in payload:
                if not isinstance(item, dict):
                    raise InvalidProviderResponse()
                label = item.get('display_name')
                lat = item.get('lat')
                lon = item.get('lon')
                try:
                    latitude = float(lat)
                    longitude = float(lon)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise InvalidProviderResponse() from exc
                if (
                    not isinstance(label, str)
                    or not math.isfinite(latitude) or not -90 <= latitude <= 90
                    or not math.isfinite(longitude) or not -180 <= longitude <= 180
                ):
                    raise InvalidProviderResponse()
                results.append({'label': label, 'latitude': latitude, 'longitude': longitude})
            cache.set(cache_key, results, timeout=SEARCH_CACHE_SECONDS)
        except (LocationProviderUnavailable, InvalidProviderResponse) as exc:
            _raise_provider_error(exc)
        return success(results, meta={'next_cursor': None})


class ReverseGeocodeView(LocationView):
    def get(self, request):
        self._require_user(request)
        if (
            set(request.query_params) != {'latitude', 'longitude'}
            or len(request.query_params.getlist('latitude')) != 1
            or len(request.query_params.getlist('longitude')) != 1
        ):
            raise ContractError(
                'The request contains invalid query parameters.', code='VALIDATION_ERROR',
                fields={'latitude': ['Required.'], 'longitude': ['Required.']},
            )
        try:
            latitude = _finite_coordinate(float(request.query_params['latitude']), 'latitude', -90, 90)
            longitude = _finite_coordinate(float(request.query_params['longitude']), 'longitude', -180, 180)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ContractError(
                'The request contains invalid coordinates.', code='VALIDATION_ERROR',
                fields={'latitude': ['Must be numeric.'], 'longitude': ['Must be numeric.']},
            ) from exc
        try:
            payload = _get_json('NOMINATIM', 'reverse', {
                'lat': latitude, 'lon': longitude, 'format': 'jsonv2',
            })
            if not isinstance(payload, dict):
                raise InvalidProviderResponse()
            label = payload.get('display_name', '')
            if label is None:
                label = ''
            if not isinstance(label, str):
                raise InvalidProviderResponse()
        except (LocationProviderUnavailable, InvalidProviderResponse) as exc:
            _raise_provider_error(exc)
        return success({'label': label, 'latitude': latitude, 'longitude': longitude})


class RoutePreviewView(LocationView):
    def post(self, request):
        self._require_user(request)
        if not isinstance(request.data, dict) or set(request.data) != {'origin', 'destination'}:
            raise ContractError(
                'The request must contain origin and destination coordinates.',
                code='VALIDATION_ERROR',
                fields={'origin': ['Required.'], 'destination': ['Required.']},
            )
        points = {}
        fields = {}
        for name in ('origin', 'destination'):
            point = request.data.get(name)
            if not isinstance(point, dict) or set(point) != {'latitude', 'longitude'}:
                fields[name] = ['Must contain latitude and longitude only.']
                continue
            try:
                points[name] = (
                    _finite_coordinate(point['latitude'], f'{name}.latitude', -90, 90),
                    _finite_coordinate(point['longitude'], f'{name}.longitude', -180, 180),
                )
            except ContractError:
                fields[name] = ['Coordinates are invalid.']
        if fields:
            raise ContractError('The request contains invalid coordinates.', code='VALIDATION_ERROR', fields=fields)
        origin = points['origin']
        destination = points['destination']
        try:
            from rides.phase2 import RouteUnavailable, route as routed_trip
            result = routed_trip([origin, destination])
        except RouteUnavailable as exc:
            raise ContractError(
                'The location provider is temporarily unavailable.',
                code='PROVIDER_UNAVAILABLE', status_code=503,
            ) from exc
        return success({'distance_m': result['distance_m'], 'geometry': result['geometry']})
