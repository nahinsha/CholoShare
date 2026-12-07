"""Phase 2 route and service-area operations."""

import math
import time
from hashlib import sha256

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from shapely.geometry import Point, shape
from shapely.geometry import LineString
from shapely.ops import unary_union
from shapely.validation import explain_validity

from .models import ServiceArea


class ServiceAreaUnavailable(Exception):
    pass


class RouteUnavailable(Exception):
    pass


class PointOutsideServiceArea(Exception):
    pass


def is_phase2():
    return getattr(settings, 'CHOLOSHARE_MATCHING_PHASE', 'PHASE2') == 'PHASE2'


def _geometry_value(value):
    if isinstance(value, dict) and value.get('type') == 'Feature':
        value = value.get('geometry')
    if not isinstance(value, dict) or value.get('type') not in {'Polygon', 'MultiPolygon'}:
        raise ValueError('Upload a GeoJSON Polygon or MultiPolygon.')
    try:
        result = shape(value)
    except Exception as exc:
        raise ValueError('The GeoJSON geometry is invalid.') from exc
    if result.is_empty or not result.is_valid or result.geom_type not in {'Polygon', 'MultiPolygon'}:
        raise ValueError(f'The GeoJSON geometry is invalid: {explain_validity(result)}')
    min_x, min_y, max_x, max_y = result.bounds
    if min_x < -180 or max_x > 180 or min_y < -90 or max_y > 90:
        raise ValueError('GeoJSON coordinates must be longitude/latitude values.')
    if result.area <= 0:
        raise ValueError('The service area must have non-zero area.')
    return value, result


def validate_service_area(value):
    normalized, _ = _geometry_value(value)
    return normalized


def active_service_area():
    record = ServiceArea.objects.filter(pk=1).first()
    if record is None:
        raise ServiceAreaUnavailable()
    try:
        return shape(_geometry_value(record.geometry)[0])
    except ValueError as exc:
        raise ServiceAreaUnavailable() from exc


def validate_point_in_service_area(latitude, longitude):
    try:
        area = active_service_area()
    except ServiceAreaUnavailable:
        raise
    if not area.covers(Point(float(longitude), float(latitude))):
        raise PointOutsideServiceArea()


def save_service_area(*, geometry, admin):
    normalized = validate_service_area(geometry)
    with transaction.atomic():
        record = ServiceArea.objects.select_for_update().filter(pk=1).first()
        if record is None:
            return ServiceArea.objects.create(
                id=1, geometry=normalized, version=1, updated_by=admin,
                updated_at=timezone.now(),
            )
        record.geometry = normalized
        record.version += 1
        record.updated_by = admin
        record.updated_at = timezone.now()
        record.save(update_fields=['geometry', 'version', 'updated_by', 'updated_at'])
        return record


def _coordinates(points):
    return ';'.join(f'{longitude:.6f},{latitude:.6f}' for latitude, longitude in points)


def route(points, *, retries=True):
    """Return authoritative OSRM road distance, duration and GeoJSON geometry."""
    from locations.api import InvalidProviderResponse, LocationProviderRateLimited, LocationProviderUnavailable, _get_json
    if len(points) < 2:
        raise ValueError('At least two route points are required.')
    path = f"route/v1/driving/{_coordinates(points)}"
    cache_key = 'choloshares:osrm:route:v1:' + sha256(path.encode('ascii')).hexdigest()
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    attempts = 3 if retries else 1
    for attempt in range(attempts):
        try:
            result = _get_json('OSRM', path, {
                'overview': 'full', 'geometries': 'geojson', 'steps': 'false',
            }, enforce_min_interval=(attempt == 0))
            if not isinstance(result, dict) or result.get('code') != 'Ok':
                raise InvalidProviderResponse()
            routes = result.get('routes')
            if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
                raise InvalidProviderResponse()
            selected = routes[0]
            distance = selected.get('distance')
            duration = selected.get('duration')
            geometry = selected.get('geometry')
            coords = geometry.get('coordinates') if isinstance(geometry, dict) else None
            if (
                isinstance(distance, bool) or not isinstance(distance, (int, float)) or not math.isfinite(distance) or distance <= 0
                or isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0
                or geometry.get('type') != 'LineString'
                or not isinstance(coords, list) or len(coords) < 2
            ):
                raise InvalidProviderResponse()
            for coord in coords:
                if (
                    not isinstance(coord, list) or len(coord) < 2
                    or any(isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) for item in coord[:2])
                    or not -180 <= coord[0] <= 180 or not -90 <= coord[1] <= 90
                ):
                    raise InvalidProviderResponse()
            result = {
                'distance_m': max(1, int(round(distance))),
                'duration_s': max(1, int(round(duration))),
                'geometry': geometry,
                'legs': selected.get('legs') or [],
            }
            cache.set(cache_key, result, timeout=30)
            return result
        except (LocationProviderUnavailable, InvalidProviderResponse) as exc:
            if isinstance(exc, LocationProviderRateLimited):
                raise RouteUnavailable() from exc
            if attempt + 1 == attempts:
                raise RouteUnavailable() from exc
            time.sleep(0.15 * (2 ** attempt))
    raise RouteUnavailable()


def haversine_metres(latitude1, longitude1, latitude2, longitude2):
    radius = 6_371_000
    lat1, lat2 = math.radians(latitude1), math.radians(latitude2)
    delta_lat = lat2 - lat1
    delta_lng = math.radians(longitude2 - longitude1)
    value = math.sin(delta_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lng / 2) ** 2
    return 2 * radius * math.asin(min(1, math.sqrt(value)))


def _project_line(geojson, latitude_origin):
    coords = geojson.get('coordinates') if isinstance(geojson, dict) else None
    if not isinstance(coords, list) or len(coords) < 2:
        return None
    scale_x = 111_320 * math.cos(math.radians(latitude_origin))
    return LineString([(point[0] * scale_x, point[1] * 111_320) for point in coords])


def routes_compatible(candidate, member_rides, pool):
    if not candidate.route_geometry or not pool.route_geometry:
        return False
    latitude_origin = float(candidate.pickup_lat)
    candidate_line = _project_line(candidate.route_geometry, latitude_origin)
    member_lines = [
        _project_line(member.route_geometry, latitude_origin)
        for member in member_rides
    ]
    member_lines = [line for line in member_lines if line is not None]
    if candidate_line is None or not member_lines:
        return False
    combined = unary_union(member_lines)
    overlap = candidate_line.intersection(combined.buffer(250)).length
    overlap_ratio = overlap / max(1, min(candidate_line.length, combined.length))
    if overlap_ratio < 0.60:
        return False
    cand_coords = candidate.route_geometry['coordinates']
    cx, cy = cand_coords[-1][0] - cand_coords[0][0], cand_coords[-1][1] - cand_coords[0][1]
    for member in member_rides:
        coords = (member.route_geometry or {}).get('coordinates', [])
        if len(coords) < 2:
            return False
        mx, my = coords[-1][0] - coords[0][0], coords[-1][1] - coords[0][1]
        if cx * mx + cy * my <= 0:
            return False
    return True


def plan_pool_route(candidate, members, pool):
    """Insert the candidate's pickup/dropoff, then enforce each current rider's detour."""
    if not pool.route_stops:
        return None
    active_ids = {str(member.pk) for member in members}
    base = [stop for stop in pool.route_stops if stop.get('ride_id') in active_ids]
    new_stops = [
        {'kind': 'PICKUP', 'ride_id': str(candidate.pk), 'latitude': float(candidate.pickup_lat), 'longitude': float(candidate.pickup_lng)},
        {'kind': 'DROPOFF', 'ride_id': str(candidate.pk), 'latitude': float(candidate.dest_lat), 'longitude': float(candidate.dest_lng)},
    ]
    options = []
    for pickup_index in range(len(base) + 1):
        for dropoff_index in range(pickup_index + 1, len(base) + 2):
            ordered = base.copy()
            ordered.insert(pickup_index, new_stops[0])
            ordered.insert(dropoff_index, new_stops[1])
            added = 0
            for index in (pickup_index, dropoff_index):
                stop = ordered[index]
                if index > 0:
                    before = ordered[index - 1]
                    added += haversine_metres(before['latitude'], before['longitude'], stop['latitude'], stop['longitude'])
                else:
                    added += haversine_metres(float(candidate.pickup_lat), float(candidate.pickup_lng), stop['latitude'], stop['longitude'])
            options.append((added, ordered))
    options.sort(key=lambda option: option[0])
    for _, ordered in options:
        result = route([(stop['latitude'], stop['longitude']) for stop in ordered])
        legs = result['legs']
        if len(legs) != len(ordered) - 1:
            continue
        indexes = {}
        for index, stop in enumerate(ordered):
            indexes.setdefault(stop['ride_id'], {})[stop['kind']] = index
        acceptable = True
        for member in members:
            pair = indexes.get(str(member.pk), {})
            if 'PICKUP' not in pair or 'DROPOFF' not in pair or pair['DROPOFF'] <= pair['PICKUP']:
                acceptable = False
                break
            pooled_distance = sum(
                int(round(legs[index].get('distance', 0)))
                for index in range(pair['PICKUP'], pair['DROPOFF'])
            )
            detour = max(0, pooled_distance - member.distance_m)
            if detour > 3000 or detour > member.distance_m * 0.20:
                acceptable = False
                break
        if acceptable:
            return {**result, 'stops': ordered}
    return None
