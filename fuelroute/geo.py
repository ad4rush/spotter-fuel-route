import math
import re
import unicodedata
from dataclasses import dataclass

METERS_PER_MILE = 1609.344
METERS_PER_DEGREE = 111_195
US_STATES = frozenset("""
AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO
MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY
""".split())


@dataclass(frozen=True, slots=True)
class Point:
    lon: float
    lat: float

    def geojson(self):
        return [self.lon, self.lat]


def normalize(text):
    latin = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", latin.lower()))


def longitude_delta(lon, reference):
    return (lon - reference + 180) % 360 - 180


def distance_m(a, b):
    y = math.radians(b.lat - a.lat)
    x = math.radians(longitude_delta(b.lon, a.lon))
    h = math.sin(y / 2) ** 2 + math.cos(math.radians(a.lat)) * math.cos(
        math.radians(b.lat)
    ) * math.sin(x / 2) ** 2
    return 2 * 6_371_009 * math.asin(math.sqrt(min(h, 1.0)))
