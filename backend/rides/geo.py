"""Phase 1 zone snapping from explicitly configured, approved zone centers."""

import json
import math

from django.conf import settings


EARTH_RADIUS_METRES = 6_371_000
MAX_ZONE_SNAP_METRES = 750


class ZoneCentersUnavailable(Exception):
    pass


class PointOutsideCorridor(Exception):
    pass


def _zone_centers():
    raw = getattr(settings, 'PHASE1_ZONE_CENTERS_JSON', '')
    try:
        centers = json.loads(raw) if isinstance(raw, str) and raw else raw
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ZoneCentersUnavailable() from exc
    if not isinstance(centers, dict) or set(centers) != {'0', '1', '2'}:
        raise ZoneCentersUnavailable()
    result = {}
    for key, value in centers.items():
        if not isinstance(value, dict) or set(value) != {'latitude', 'longitude'}:
            raise ZoneCentersUnavailable()
        lat, lon = value['latitude'], value['longitude']
        if (
            isinstance(lat, bool) or not isinstance(lat, (int, float))
            or isinstance(lon, bool) or not isinstance(lon, (int, float))
            or not math.isfinite(lat) or not math.isfinite(lon)
            or not -90 <= lat <= 90 or not -180 <= lon <= 180
        ):
            raise ZoneCentersUnavailable()
        result[int(key)] = (float(lat), float(lon))
    return result


def _distance_metres(point, center):
    lat1, lon1 = map(math.radians, point)
    lat2, lon2 = map(math.radians, center)
    delta_lat, delta_lon = lat2 - lat1, lon2 - lon1
    a = math.sin(delta_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
    return 2 * EARTH_RADIUS_METRES * math.asin(min(1, math.sqrt(a)))


def snap_zone(latitude, longitude):
    centers = _zone_centers()
    point = (float(latitude), float(longitude))
    zone, distance = min(
        ((zone, _distance_metres(point, center)) for zone, center in centers.items()),
        key=lambda item: item[1],
    )
    if distance > MAX_ZONE_SNAP_METRES:
        raise PointOutsideCorridor()
    return zone


def corridor_distance_metres(pickup_zone, destination_zone):
    return abs(destination_zone - pickup_zone) * 2000
