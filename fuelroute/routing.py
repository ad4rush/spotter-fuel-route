import math
import time
from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import accumulate
from threading import Lock
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache

from .errors import ApiError
from .geo import Point
from .upstream import get_json

_REQUEST_LOCK = Lock()
_last_request = 0.0
_NO_ROUTE_TTL = 300
_ROUTE_TTL = 3600


@dataclass(frozen=True, slots=True)
class Route:
    points: tuple[Point, ...]
    cumulative_m: tuple[float, ...]
    duration_s: float
    expires_at: float | None = None

    @property
    def length_m(self):
        return self.cumulative_m[-1]


def no_driving_route():
    return ApiError(422, "no_driving_route", "No road route was found between the endpoints.")


def cached_route(key):
    cached = cache.get(key)
    if cached is False:
        raise no_driving_route()
    return cached


def driving_route(start, finish):
    global _last_request
    if start == finish:
        return Route((start, finish), (0.0, 0.0), 0.0)

    coordinates = f"{start.lon:.6f},{start.lat:.6f};{finish.lon:.6f},{finish.lat:.6f}"
    provider = settings.OSRM_URL
    key = "osrm:" + sha256(f"{provider}/{coordinates}".encode()).hexdigest()
    if (result := cached_route(key)) is not None:
        return result

    query = urlencode({
        "overview": "full",
        "geometries": "polyline6",
        "annotations": "distance",
        "steps": "false",
        "generate_hints": "false",
        "radiuses": "5000;5000",
    })
    # The public endpoint allows one request per second. Coalesce identical cache misses.
    with _REQUEST_LOCK:
        if (result := cached_route(key)) is not None:
            return result
        wait = 1.0 - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()
        data = get_json(f"{provider}/{coordinates}?{query}", "OSRM", parse_bad_request=True)
        try:
            result = parse_route(data)
        except ApiError as exc:
            if exc.code == "no_driving_route":
                cache.set(key, False, timeout=_NO_ROUTE_TTL)
            raise
        result = replace(result, expires_at=time.monotonic() + _ROUTE_TTL)
        cache.set(key, result, timeout=_ROUTE_TTL)
    return result


def decode_polyline6(encoded):
    """Yield longitude/latitude points from OSRM's six-decimal delta encoding."""
    longitude = latitude = value = shift = 0
    latitude_next = True
    for char in encoded:
        group = ord(char) - 63
        if not 0 <= group <= 63 or shift > 30:
            raise ValueError("Invalid encoded route geometry")
        value |= (group & 31) << shift
        if group & 32:
            shift += 5
            continue
        delta = ~(value >> 1) if value & 1 else value >> 1
        if latitude_next:
            latitude += delta
        else:
            longitude += delta
            yield Point(longitude / 1_000_000, latitude / 1_000_000)
        latitude_next = not latitude_next
        value = shift = 0
    if shift or not latitude_next:
        raise ValueError("Truncated encoded route geometry")


def parse_route(data):
    if isinstance(data, dict) and data.get("code") in ("NoRoute", "NoSegment"):
        raise no_driving_route()
    try:
        route = data["routes"][0]
        geometry = route["geometry"]
        points = (
            tuple(decode_polyline6(geometry)) if isinstance(geometry, str)
            else tuple(Point(*point) for point in geometry["coordinates"])
        )
        segments = [
            segment for leg in route["legs"] for segment in leg["annotation"]["distance"]
        ]
        duration = route["duration"]
        if len(points) < 2 or len(segments) != len(points) - 1:
            raise ValueError("Geometry and distance annotations are misaligned")
        if any(
            type(point.lon) not in (int, float) or type(point.lat) not in (int, float)
            or not (-180 <= point.lon <= 180 and -90 <= point.lat <= 90)
            for point in points
        ):
            raise ValueError("Invalid route coordinates")
        if any(type(segment) not in (int, float) or segment < 0 or not math.isfinite(segment) for segment in segments):
            raise ValueError("Invalid distance annotation")
        cumulative = tuple(accumulate(segments, initial=0.0))
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0 or not math.isfinite(cumulative[-1]):
            raise ValueError("Invalid route totals")
        return Route(points, cumulative, duration)
    except (KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
        raise ApiError(502, "invalid_route_response", "OSRM returned an incomplete route.") from exc
