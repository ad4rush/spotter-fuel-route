import csv
import gzip
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import caches
from shapely.geometry import Point as GeometryPoint, shape
from shapely.ops import unary_union
from shapely.prepared import prep

from .errors import ApiError
from .geo import Point, US_STATES, normalize
from .upstream import get_json


@dataclass(frozen=True, slots=True)
class Location:
    point: Point
    label: str
    source: str


@lru_cache(maxsize=1)
def us_boundary():
    with gzip.open(settings.DATA_DIR / "us-states.geojson.gz", "rt", encoding="utf-8") as file:
        data = json.load(file)
    return prep(unary_union([shape(feature["geometry"]) for feature in data["features"]]))


def in_usa(point):
    return us_boundary().covers(GeometryPoint(point.lon, point.lat))


@lru_cache(maxsize=1)
def gazetteer():
    cities = {}
    names = {}
    postal_codes = {}
    with gzip.open(settings.DATA_DIR / "us-places.csv.gz", "rt", encoding="utf-8") as file:
        for name, state, lat, lon, population in csv.reader(file):
            population = int(population)
            location = Location(Point(float(lon), float(lat)), f"{name}, {state}", "geonames_place")
            key = (normalize(name), state)
            if key not in cities or population > cities[key][0]:
                cities[key] = (population, location)
                names.setdefault(key[0], set()).add(state)
    with gzip.open(settings.DATA_DIR / "us-postal.csv.gz", "rt", encoding="utf-8") as file:
        for postal, name, state, lat, lon in csv.reader(file):
            postal_codes.setdefault(postal, Location(
                Point(float(lon), float(lat)), f"{name}, {state} {postal}", "geonames_zip"
            ))
    return cities, names, postal_codes


CITY_ALIASES = {
    ("new york", "NY"): "new york city",
    ("nyc", "NY"): "new york city",
    ("saint louis", "MO"): "st louis",
    ("st louis", "MO"): "saint louis",
}


def city_location(city, state):
    cities = gazetteer()[0]
    name = normalize(city)
    record = cities.get((name, state)) or cities.get((CITY_ALIASES.get((name, state)), state))
    return record[1] if record else None


def coordinates(lon, lat):
    if type(lon) not in (int, float) or type(lat) not in (int, float):
        raise ApiError(400, "invalid_location", "Latitude and longitude must be numbers.")
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ApiError(400, "invalid_location", "Latitude or longitude is out of range.")
    point = Point(round(lon, 6), round(lat, 6))
    if not in_usa(point):
        raise ApiError(422, "outside_usa", "Both endpoints must be in the 50 U.S. states or D.C.")
    return Location(point, f"{point.lat:g}, {point.lon:g}", "coordinates")


def parse_location(value):
    if isinstance(value, dict) and set(value) == {"lat", "lon"}:
        return coordinates(value["lon"], value["lat"])
    if not isinstance(value, str) or not value.strip() or len(value) > 250:
        raise ApiError(400, "invalid_location", "Use a U.S. city, ZIP code, street address, or {lat, lon}.")
    value = " ".join(value.split())
    match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?),\s*([+-]?\d+(?:\.\d+)?)", value)
    if match:
        lat, lon = map(float, match.groups())
        return coordinates(lon, lat)

    _, names, postal_codes = gazetteer()
    if re.fullmatch(r"\d{5}(?:-\d{4})?", value):
        if location := postal_codes.get(value[:5]):
            return location
    elif re.match(r"^\d+\s+\S", value):
        return geocode_address(value)
    else:
        match = re.fullmatch(r"(.+?)(?:,\s*|\s+)([a-zA-Z]\.?[a-zA-Z]\.?)", value)
        if match:
            city, state = match.groups()
            state = state.replace(".", "").upper()
            if state in US_STATES:
                if location := city_location(city, state):
                    return location
        if normalize(value) in {"new york", "nyc"}:
            return city_location("New York City", "NY")
        states = names.get(normalize(value), set())
        if len(states) == 1:
            return city_location(value, next(iter(states)))
        if len(states) > 1:
            raise ApiError(422, "ambiguous_location", f'Add a two-letter state code to "{value}".')
    raise ApiError(422, "location_not_found", f'No U.S. match for "{value}". Try City, ST or a ZIP code.')


def geocode_address(address):
    cache = caches["geocodes"]
    provider = settings.CENSUS_URL
    key = sha256(f"{provider}|{address.casefold()}".encode()).hexdigest()
    if (cached := cache.get(key)) is not None:
        return cached
    query = urlencode({"address": address, "benchmark": "Public_AR_Current", "format": "json"})
    payload = get_json(f"{provider}?{query}", "US Census geocoder")
    try:
        matches = payload["result"]["addressMatches"]
        if not isinstance(matches, list):
            raise ValueError("Invalid address match list")
        choices = [match for match in matches if match["addressComponents"]["state"] in US_STATES]
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError(502, "invalid_geocoder_response", "The geocoder returned an incomplete response.") from exc
    if not choices:
        raise ApiError(422, "location_not_found", f'No U.S. street-address match for "{address}".')
    if len(choices) > 1:
        raise ApiError(422, "ambiguous_location", "Add a ZIP code to disambiguate the street address.")
    match = choices[0]
    try:
        lon = match["coordinates"]["x"]
        lat = match["coordinates"]["y"]
        label = match["matchedAddress"]
        if type(lon) not in (int, float) or type(lat) not in (int, float):
            raise ValueError("Invalid geocoder coordinate types")
        if not (-180 <= lon <= 180 and -90 <= lat <= 90) or not isinstance(label, str) or not label:
            raise ValueError("Invalid geocoder location")
        result = Location(Point(round(lon, 6), round(lat, 6)), label, "census_address")
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError(502, "invalid_geocoder_response", "The geocoder returned an incomplete response.") from exc
    cache.set(key, result)
    return result
