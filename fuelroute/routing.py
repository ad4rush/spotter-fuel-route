import math
import time
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class Route:
    points: tuple[Point, ...]
    cumulative_m: tuple[float, ...]
    duration_s: float

    @property
    def length_m(self):
        return self.cumulative_m[-1]


def driving_route(start, finish):
    global _last_request
    if start == finish:
        return Route((start, finish), (0.0, 0.0), 0.0)

    coordinates = f"{start.lon:.6f},{start.lat:.6f};{finish.lon:.6f},{finish.lat:.6f}"
    key = f"osrm:{coordinates}"
    if (result := cache.get(key)) is not None:
        return result

    query = urlencode({
        "overview": "full",
        "geometries": "geojson",
        "annotations": "distance",
        "steps": "false",
        "generate_hints": "false",
        "radiuses": "5000;5000",
    })
    # The public endpoint allows one request per second. Coalesce identical cache misses.
    with _REQUEST_LOCK:
        if (result := cache.get(key)) is not None:
            return result
        wait = 1.0 - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()
        data = get_json(f"{settings.OSRM_URL}/{coordinates}?{query}", "OSRM", parse_bad_request=True)
        result = parse_route(data)
        cache.set(key, result)
    return result


def parse_route(data):
    if data.get("code") in {"NoRoute", "NoSegment"}:
        raise ApiError(422, "no_driving_route", "No road route was found between the endpoints.")
    try:
        route = data["routes"][0]
        points = tuple(Point(*point) for point in route["geometry"]["coordinates"])
        segments = [
            segment for leg in route["legs"] for segment in leg["annotation"]["distance"]
        ]
        if len(points) < 2 or len(segments) != len(points) - 1:
            raise ValueError("Geometry and distance annotations are misaligned")
        if any(segment < 0 or not math.isfinite(segment) for segment in segments):
            raise ValueError("Invalid distance annotation")
        return Route(points, tuple(accumulate(segments, initial=0.0)), route["duration"])
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ApiError(502, "invalid_route_response", "OSRM returned an incomplete route.") from exc
