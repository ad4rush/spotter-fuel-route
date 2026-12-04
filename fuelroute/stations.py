import csv
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from statistics import median

from django.conf import settings
from shapely.geometry import LineString, Point as GeometryPoint, box
from shapely.strtree import STRtree

from .errors import ApiError
from .geo import METERS_PER_DEGREE, METERS_PER_MILE, Point, US_STATES, distance_m, longitude_delta, normalize
from .locations import in_usa
from .optimizer import StationOnRoute
from .station_locations import locate_station

MATCHED_CORRIDOR_MILES = 2
LOCALITY_CORRIDOR_MILES = 1.25
ACCESS_MULTIPLIER = 1.5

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


def load_catalog():
    path = settings.FUEL_CSV
    try:
        return read_catalog(path, path.stat().st_mtime_ns)
    except (OSError, ValueError) as exc:
        raise ApiError(503, "fuel_data_unavailable", "The fuel dataset could not be loaded.") from exc


@lru_cache(maxsize=3)
def read_catalog(path, modified_ns):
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
    index = STRtree([LineString([a.geojson(), b.geojson()]) for a, b in segments])
    min_lon = min(point.lon for point in points)
    max_lon = max(point.lon for point in points)
    min_lat = min(point.lat for point in points)
    max_lat = max(point.lat for point in points)
    pad_y = MATCHED_CORRIDOR_MILES * METERS_PER_MILE / METERS_PER_DEGREE
    pad_x = pad_y / math.cos(math.radians(max(abs(min_lat), abs(max_lat)) + pad_y))
    candidate_ids = set()
    for shift in (-360, 0, 360):
        candidate_ids.update(catalog.index.query(
            box(min_lon - pad_x + shift, min_lat - pad_y, max_lon + pad_x + shift, max_lat + pad_y)
        ))

    results = []
    for candidate_id in candidate_ids:
        station = catalog.stations[candidate_id]
        lon = reference + longitude_delta(station.point.lon, reference)
        lat = station.point.lat
        nearby = index.query(box(lon - pad_x, lat - pad_y, lon + pad_x, lat + pad_y))
        nearest = min(
            ((*project(Point(lon, lat), *segments[i]), i) for i in nearby),
            key=lambda item: (item[0], item[3]), default=None,
        )
        cutoff = LOCALITY_CORRIDOR_MILES if station.location_source == "locality_estimate" else MATCHED_CORRIDOR_MILES
        if nearest is not None and nearest[0] <= cutoff * METERS_PER_MILE:
            offset, fraction, point, i = nearest
            start_m, end_m = route.cumulative_m[i:i + 2]
            access_m = offset * ACCESS_MULTIPLIER
            if station.location_source == "osm_exit_estimate":
                access_m += 0.5 * METERS_PER_MILE
            results.append(StationOnRoute(
                station, start_m + fraction * (end_m - start_m), access_m, point,
            ))

    return sorted(results, key=lambda stop: (stop.milepost_m, stop.access_m, stop.station.price, stop.station.id))


def starting_price(point, catalog):
    local = [
        station for station in catalog.stations
        if abs(point.lat - station.point.lat) < 0.75 and distance_m(point, station.point) <= 50 * METERS_PER_MILE
    ]
    if not local:
        return catalog.median_price, "dataset_median"
    nearest = min(local, key=lambda station: (distance_m(point, station.point), station.price, station.id))
    return nearest.price, "nearest_priced_station"
