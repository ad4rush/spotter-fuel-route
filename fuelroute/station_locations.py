import csv
import gzip
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache

from django.conf import settings
from shapely.geometry import Point as GeometryPoint, box
from shapely.strtree import STRtree

from .geo import METERS_PER_DEGREE, METERS_PER_MILE, Point, distance_m, normalize
from .locations import city_location


BRAND_PATTERNS = {
    "pilot": r"\bpilot\b",
    "flying j": r"\bflying j\b",
    "love's": r"\blove s\b|\bloves\b",
    "petro": r"\bpetro\b",
    "ta": r"\bta\b|\btravelcenters of america\b|\btravel centers of america\b",
    "kwik trip": r"\bkwik trip\b",
    "casey's": r"\bcasey s\b|\bcaseys\b",
    "circle k": r"\bcircle k\b",
    "maverik": r"\bmaverik\b",
    "speedway": r"\bspeedway\b",
    "road ranger": r"\broad ranger\b",
    "sapp bros": r"\bsapp bros\b|\bsapp brothers\b",
}
GENERIC_WORDS = {"the", "truck", "stop", "truckstop", "travel", "center", "plaza", "fuel", "station", "inc"}


def brand(name):
    return next((key for key, pattern in BRAND_PATTERNS.items() if re.search(pattern, name)), None)


def store_number(name):
    match = re.search(r"(?:#|\bstore\s+)\s*0*(\d+)", name, re.I)
    return int(match[1]) if match else None


def name_score(source, destination):
    a, b = normalize(source), normalize(destination)
    if a == b:
        return 1.0
    a_brand, b_brand = brand(a), brand(b)
    a_number, b_number = store_number(source), store_number(destination)
    if a_brand and a_brand == b_brand:
        if a_number is not None and b_number is not None:
            return 1.0 if a_number == b_number else 0.0
        return 0.92
    key = lambda name: " ".join(word for word in name.split() if word not in GENERIC_WORDS)
    a, b = key(a), key(b)
    if not a or not b or a_brand or b_brand or min(len(a), len(b)) < 4:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


ADDRESS_EXIT = re.compile(r"\b(I|US|SR|SH|[A-Z]{2})\s*[- ]?\s*(\d+)\s*,?\s*EXIT\s*(\d+[A-Z]?)\b", re.I)
ROAD_NUMBER = re.compile(r"\b(I|US|SR|SH|[A-Z]{2})\s*[- ]?\s*(\d+)\b", re.I)
EXIT_NUMBER = re.compile(r"^\d+[A-Z]?$", re.I)


def road_key(road_type, number):
    road_type = road_type.upper()
    return (road_type if road_type in {"I", "US"} else "SR", int(number))


@lru_cache(maxsize=1)
def osm_exits():
    exits = defaultdict(set)
    with gzip.open(settings.DATA_DIR / "osm-exits.csv.gz", "rt", encoding="utf-8") as file:
        for road, exit_number, state, lat, lon in csv.reader(file):
            exit_number = exit_number.strip().upper()
            if not EXIT_NUMBER.fullmatch(exit_number):
                continue
            for road_type, number in ROAD_NUMBER.findall(road):
                exits[(state, *road_key(road_type, number), exit_number)].add(Point(float(lon), float(lat)))
    return exits


def exit_candidates(rows, state, locality):
    exit_index = osm_exits()
    points = set()
    for row in rows:
        for road_type, number, exit_number in ADDRESS_EXIT.findall(row["Address"]):
            key = (state, *road_key(road_type, number), exit_number.upper())
            points.update(exit_index.get(key, ()))
    if not points:
        return []
    if locality is None:
        center = min(points, key=lambda point: (point.lat, point.lon))
        return sorted(points, key=lambda point: (distance_m(center, point), point.lat, point.lon)) if all(
            distance_m(center, point) <= METERS_PER_MILE for point in points
        ) else []
    ranked = sorted(points, key=lambda point: (distance_m(locality, point), point.lat, point.lon))
    if distance_m(locality, ranked[0]) > 23 * METERS_PER_MILE:
        return []
    return [point for point in ranked if distance_m(ranked[0], point) <= 1.25 * METERS_PER_MILE]


@dataclass(frozen=True, slots=True)
class OsmStation:
    id: str
    name: str
    brand: str | None
    number: int | None
    city: str
    state: str
    point: Point


@lru_cache(maxsize=1)
def osm_stations():
    stations = []
    stores = defaultdict(list)
    with gzip.open(settings.DATA_DIR / "osm-fuel.csv.gz", "rt", encoding="utf-8") as file:
        for osm_id, name, ref, city, state, lat, lon in csv.reader(file):
            chain = brand(normalize(name))
            number = store_number(name)
            if number is None and ref.strip().isdigit():
                number = int(ref)
            station = OsmStation(osm_id, name, chain, number, normalize(city), state, Point(float(lon), float(lat)))
            stations.append(station)
            if chain and number is not None:
                stores[(chain, number, state)].append(station)
    tree = STRtree([GeometryPoint(station.point.lon, station.point.lat) for station in stations])
    return stations, stores, tree


def nearby_osm(anchor, radius_miles, stations, tree):
    dy = radius_miles * METERS_PER_MILE / METERS_PER_DEGREE
    dx = dy / math.cos(math.radians(anchor.lat))
    return (
        stations[i] for i in tree.query(box(anchor.lon - dx, anchor.lat - dy, anchor.lon + dx, anchor.lat + dy))
        if distance_m(stations[i].point, anchor) <= radius_miles * METERS_PER_MILE
    )


def best_osm(rows, city, state, locality, exits):
    stations, stores, tree = osm_stations()
    names = [(row["Truckstop Name"], brand(normalize(row["Truckstop Name"])), store_number(row["Truckstop Name"]))
             for row in rows]
    anchor = exits[0] if exits else locality
    exact = {
        station for _, chain, number in names for station in stores.get((chain, number, state), ())
        if anchor is None or distance_m(station.point, anchor) <= 12 * METERS_PER_MILE
    }
    if exact:
        nearest = min(exact, key=lambda station: (distance_m(station.point, anchor) if anchor else 0, station.id))
        if all(distance_m(nearest.point, station.point) <= 0.25 * METERS_PER_MILE for station in exact):
            return nearest.point

    if not anchor:
        return None
    candidates = {
        candidate for candidate in nearby_osm(anchor, 1.7 if exits else 4, stations, tree)
        if candidate.state == state
    }
    scores = []
    city = normalize(city)
    for candidate in candidates:
        offset_m = min(distance_m(point, candidate.point) for point in exits) if exits else distance_m(anchor, candidate.point)
        confidence = 0.0
        for name, chain, number in names:
            if chain and chain == candidate.brand and number is not None and candidate.number not in {None, number}:
                continue
            name_match = name_score(name, candidate.name)
            if name_match < 0.9:
                continue
            if candidate.city and candidate.city != city and offset_m > 1.25 * METERS_PER_MILE:
                continue
            confidence = max(confidence, name_match + 0.07 * (candidate.city == city))
        if confidence:
            score = confidence - 0.03 * offset_m / METERS_PER_MILE
            scores.append((score, offset_m, candidate))

    if not scores:
        return None
    scores.sort(key=lambda item: (-item[0], item[1], item[2].id))
    score, _, best = scores[0]
    for runner_up_score, _, candidate in scores[1:]:
        if score - runner_up_score >= 0.025:
            break
        if distance_m(candidate.point, best.point) > 0.3 * METERS_PER_MILE:
            return None
    return best.point


def locate_station(rows, city, state):
    location = city_location(city, state)
    locality = location.point if location else None
    exits = exit_candidates(rows, state, locality)
    if (point := best_osm(rows, city, state, locality, exits)) is not None:
        return point, "osm_station_match"
    if exits:
        return exits[0], "osm_exit_estimate"
    return locality, "locality_estimate"
