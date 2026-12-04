import csv
import math
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from statistics import median
from threading import Lock

import numpy as np
from django.conf import settings
from shapely import box
from shapely.geometry import Point as GeometryPoint
from shapely.strtree import STRtree

from .errors import ApiError
from .geo import METERS_PER_DEGREE, METERS_PER_MILE, Point, US_STATES, distance_m, longitude_delta, normalize
from .locations import in_usa
from .optimizer import StationOnRoute
from .station_locations import locate_station

MATCHED_CORRIDOR_MILES = 2
LOCALITY_CORRIDOR_MILES = 1.25
ACCESS_MULTIPLIER = 1.5
_CATALOG_LOCK = Lock()
_CATALOG_LOADER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fuel-catalog")
_START_PRICE_RADIUS_M = 50 * METERS_PER_MILE

REQUIRED_COLUMNS = {"OPIS Truckstop ID", "Truckstop Name", "Address", "City", "State", "Retail Price"}


@dataclass(frozen=True, slots=True)
class Station:
    id: str
    name: str
    address: str
    city: str
    state: str
    price: float
    point: Point
    location_source: str


@dataclass(frozen=True, slots=True)
class Catalog:
    stations: tuple[Station, ...]
    index: STRtree
    median_price: float
    dataset: str
    coverage: dict
    revision: tuple | None = None


def explicit_point(row):
    try:
        lat, lon = float(row.get("Latitude", "")), float(row.get("Longitude", ""))
    except (TypeError, ValueError):
        return None
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        point = Point(lon, lat)
        if in_usa(point):
            return point
    return None


def prepare_catalog():
    # The first catalog build can run while the request waits for OSRM.
    if not read_catalog.cache_info().currsize:
        return _CATALOG_LOADER.submit(load_catalog)
    return None


def catalog_revision():
    path = settings.FUEL_CSV
    try:
        info = path.stat()
    except OSError as exc:
        raise ApiError(503, "fuel_data_unavailable", "The fuel dataset could not be loaded.") from exc
    return path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def load_catalog():
    try:
        with _CATALOG_LOCK:
            return read_catalog(*catalog_revision())
    except (OSError, ValueError) as exc:
        raise ApiError(503, "fuel_data_unavailable", "The fuel dataset could not be loaded.") from exc


@lru_cache(maxsize=3)
def read_catalog(path, revision):
    groups = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not REQUIRED_COLUMNS.issubset(reader.fieldnames or []):
            raise ValueError("Fuel CSV headers do not match the assessment format")
        for row in reader:
            try:
                price = float(row["Retail Price"])
            except (TypeError, ValueError):
                continue
            fields = ("OPIS Truckstop ID", "Truckstop Name", "Address", "City", "State")
            if not all(row.get(field) is not None for field in fields):
                continue
            state = row["State"].strip().upper()
            station_id = row["OPIS Truckstop ID"].strip()
            city = row["City"].strip()
            if state in US_STATES and station_id and city and math.isfinite(price) and price > 0:
                key = station_id, normalize(city), state
                groups[key].append((row, price))

    stations = []
    coverage = Counter()
    for (station_id, _, state), records in groups.items():
        row = records[0][0]
        city = row["City"].strip()
        point = explicit_point(row)
        if point is not None:
            source = "csv_coordinates"
        else:
            point, source = locate_station([record[0] for record in records], city, state)
        if point is None:
            coverage["unlocated"] += 1
            continue
        coverage[source] += 1
        stations.append(Station(
            station_id, row["Truckstop Name"].strip(), row["Address"].strip(),
            city, state, median({price for _, price in records}), point, source,
        ))
    if not stations:
        raise ValueError("No usable fuel stations")
    return Catalog(
        tuple(stations), STRtree([GeometryPoint(station.point.lon, station.point.lat) for station in stations]),
        median(station.price for station in stations),
        "sample_prices" if path.name == "sample-prices.csv" else "supplied_prices",
        dict(coverage),
        (path, revision),
    )


def project(station, first, second):
    """Return the segment fraction, access distance, and best point in a local projection."""
    scale_x = METERS_PER_DEGREE * math.cos(math.radians(station.lat))
    x = (first.lon - station.lon) * scale_x
    y = (first.lat - station.lat) * METERS_PER_DEGREE
    dx = (second.lon - first.lon) * scale_x
    dy = (second.lat - first.lat) * METERS_PER_DEGREE
    if dx or dy:
        fraction = max(0.0, min(1.0, -(x * dx + y * dy) / (dx * dx + dy * dy)))
    else:
        fraction = 0.0
    offset = math.hypot(x + fraction * dx, y + fraction * dy)
    lon = (first.lon + fraction * (second.lon - first.lon) + 180) % 360 - 180
    point = Point(lon, first.lat + fraction * (second.lat - first.lat))
    return offset, fraction, point


def corridor_stations(route, catalog):
    reference = route.points[0].lon
    points = tuple(Point(reference + longitude_delta(point.lon, reference), point.lat) for point in route.points)
    segments = list(zip(points, points[1:]))
    pad_y = MATCHED_CORRIDOR_MILES * METERS_PER_MILE / METERS_PER_DEGREE
    max_abs_lat = max(abs(point.lat) for point in points)
    pad_x = pad_y / math.cos(math.radians(max_abs_lat + pad_y))
    # Query the existing station tree with the expanded envelope of each road segment.
    # Exact projection below removes stations that are outside the metric corridor.
    coordinates = np.array([point.geojson() for point in points])
    padding = [pad_x, pad_y]
    west, south = (np.minimum(coordinates[:-1], coordinates[1:]) - padding).T
    east, north = (np.maximum(coordinates[:-1], coordinates[1:]) + padding).T
    pairs = [catalog.index.query(box(west, south, east, north))]
    for shift, indices in (
        (-360, np.flatnonzero(east >= 180)),
        (360, np.flatnonzero(west <= -180)),
    ):
        if indices.size:
            segment_ids, station_ids = catalog.index.query(box(
                west[indices] + shift, south[indices], east[indices] + shift, north[indices],
            ))
            pairs.append((indices[segment_ids], station_ids))

    segments_by_station = defaultdict(list)
    for segment_ids, station_ids in pairs:
        for i, station_id in zip(segment_ids, station_ids):
            segments_by_station[station_id].append(i)

    results = []
    for station_id, segment_ids in segments_by_station.items():
        station = catalog.stations[station_id]
        lon = reference + longitude_delta(station.point.lon, reference)
        center = Point(lon, station.point.lat)
        for offset, i, fraction, point in station_visits(station, center, segments, segment_ids):
            start_m, end_m = route.cumulative_m[i:i + 2]
            access_m = offset * ACCESS_MULTIPLIER
            if station.location_source == "osm_exit_estimate":
                access_m += 0.5 * METERS_PER_MILE
            results.append(StationOnRoute(
                station, start_m + fraction * (end_m - start_m), access_m, point,
            ))

    return sorted(results, key=lambda stop: (stop.milepost_m, stop.access_m, stop.station.price, stop.station.id))


def station_visits(station, center, segments, segment_ids):
    """Yield the nearest projection for each continuous visit to the station corridor."""
    radius = LOCALITY_CORRIDOR_MILES if station.location_source == "locality_estimate" else MATCHED_CORRIDOR_MILES
    cutoff = radius * METERS_PER_MILE
    lon_scale = METERS_PER_DEGREE * math.cos(math.radians(center.lat))
    previous_segment = None
    best = None
    for i in sorted(set(segment_ids)):
        first, second = segments[i]
        offset, fraction, point = project(center, first, second)
        if offset > cutoff:
            continue
        if best is not None:
            # Two adjacent segments can pass the station on opposite sides of a distant turn.
            connected = i == previous_segment + 1 and math.hypot(
                (first.lon - center.lon) * lon_scale, (first.lat - center.lat) * METERS_PER_DEGREE,
            ) <= cutoff
            if not connected:
                yield best
                best = None
        if best is None or offset < best[0]:
            best = (offset, i, fraction, point)
        previous_segment = i
    if best is not None:
        yield best


def starting_price(point, catalog):
    radius_deg = _START_PRICE_RADIUS_M / METERS_PER_DEGREE
    lon_pad = radius_deg / math.cos(math.radians(abs(point.lat) + radius_deg))
    west, east = point.lon - lon_pad, point.lon + lon_pad
    south, north = point.lat - radius_deg, point.lat + radius_deg
    shifts = [0]
    if west <= -180:
        shifts.append(360)
    if east >= 180:
        shifts.append(-360)
    nearby = (
        (catalog.stations[index], index)
        for shift in shifts
        for index in catalog.index.query(box(west + shift, south, east + shift, north))
    )
    nearest = min(
        ((distance_m(point, station.point), station.price, station.id, index)
         for station, index in nearby),
        default=None,
    )
    if nearest is None or nearest[0] > _START_PRICE_RADIUS_M:
        return catalog.median_price, "dataset_median"
    return nearest[1], "nearest_priced_station"
