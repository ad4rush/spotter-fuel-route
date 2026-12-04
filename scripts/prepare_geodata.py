"""Build compact, redistributable reference data from public source snapshots."""
import csv
import gzip
import io
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

from shapely import from_wkt
from shapely.geometry import shape
from shapely.strtree import STRtree

DATA = Path(__file__).resolve().parents[1] / "data"
SOURCES = DATA / "sources"
CENSUS = {"k": "http://www.opengis.net/kml/2.2"}
STATES = set("""
AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO
MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY
""".split())


def zipped_rows(filename):
    with ZipFile(SOURCES / filename) as archive, archive.open("US.txt") as file:
        yield from csv.reader(io.TextIOWrapper(file, encoding="utf-8"), delimiter="\t")


def csv_snapshot(filename, rows):
    with (DATA / filename).open("wb") as blob:
        with gzip.GzipFile(fileobj=blob, mode="wb", mtime=0) as compressed:
            with io.TextIOWrapper(compressed, encoding="utf-8", newline="") as file:
                csv.writer(file).writerows(rows)


def kml_coordinates(ring):
    return [[float(value) for value in point.split(",")[:2]] for point in ring.text.split()]


def census_boundary():
    with ZipFile(SOURCES / "census-states.zip") as archive:
        kml = next(name for name in archive.namelist() if name.endswith(".kml"))
        root = ET.fromstring(archive.read(kml))
    for placemark in root.findall(".//k:Placemark", CENSUS):
        state = placemark.find(".//k:SimpleData[@name='STUSPS']", CENSUS).text
        if state not in STATES:
            continue
        polygons = []
        for polygon in placemark.findall(".//k:Polygon", CENSUS):
            outer = polygon.find("k:outerBoundaryIs/k:LinearRing/k:coordinates", CENSUS)
            inner = polygon.findall("k:innerBoundaryIs/k:LinearRing/k:coordinates", CENSUS)
            polygons.append([kml_coordinates(outer), *map(kml_coordinates, inner)])
        yield {"type": "Feature", "properties": {"state": state},
               "geometry": {"type": "MultiPolygon", "coordinates": polygons}}


def osm_rows(filename, boundaries):
    geometries = [shape(feature["geometry"]) for feature in boundaries]
    tree = STRtree(geometries)
    with (SOURCES / filename).open(encoding="utf-8") as file:
        for row in csv.DictReader(file):
            geometry = from_wkt(row["shape"], on_invalid="ignore")
            if geometry is None or geometry.is_empty:
                continue
            point = geometry.representative_point()
            if row.get("state") in STATES:
                state = row["state"]
            else:
                indexes = tree.query(point, predicate="intersects")
                if not len(indexes):
                    continue
                state = boundaries[indexes[0]]["properties"]["state"]
            yield row, state, round(point.y, 6), round(point.x, 6)


def main():
    csv_snapshot("us-places.csv.gz", (
        (row[1], row[10], row[4], row[5], row[14]) for row in zipped_rows("geonames-US.zip")
        if row[6] == "P" and row[7] not in {"PPLH", "PPLQ", "PPLW", "PPLX"} and row[10] in STATES
    ))
    csv_snapshot("us-postal.csv.gz", (
        (row[1], row[2], row[4], row[9], row[10]) for row in zipped_rows("geonames-postal-US.zip")
        if row[4] in STATES and row[9] and row[10]
    ))
    boundaries = list(census_boundary())
    data = {"type": "FeatureCollection", "features": boundaries}
    csv_snapshot("osm-fuel.csv.gz", (
        (row["station"].split(".org/")[-1], row["name"], row["ref"], row["city"], state, lat, lon)
        for row, state, lat, lon in osm_rows("osm-fuel-places.csv", boundaries)
    ))
    csv_snapshot("osm-exits.csv.gz", (
        (row["route"], row["number"], state, lat, lon)
        for row, state, lat, lon in osm_rows("osm-exits.csv", boundaries)
    ))
    (DATA / "us-states.geojson.gz").write_bytes(gzip.compress(
        json.dumps(data, separators=(",", ":")).encode(), mtime=0
    ))


if __name__ == "__main__":
    main()
