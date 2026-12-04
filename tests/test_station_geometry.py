import os
import random
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase, override_settings
from shapely.geometry import Point as GeometryPoint
from shapely.strtree import STRtree

from fuelroute.errors import ApiError
from fuelroute.geo import METERS_PER_MILE, Point
from fuelroute.planner import plan_with_coverage, route_line
from fuelroute.routing import Route
from fuelroute.optimizer import StationOnRoute
from fuelroute.stations import Catalog, Station, corridor_stations, load_catalog, project, starting_price


def station(station_id, lon, lat, price=3.0, source="osm_station_match"):
    return Station(station_id, station_id, "", "Test", "IL", price, Point(lon, lat), source)


def catalog(*stations):
    return Catalog(stations, STRtree([GeometryPoint(s.point.geojson()) for s in stations]),
                   3.5, "test", {})


class StationGeometryTests(SimpleTestCase):
    def test_antimeridian_stations_and_route_geojson(self):
        points = (Point(179.98, 52), Point(-179.98, 52))
        route = Route(points, (0., 3000.), 250)
        stores = catalog(station("east", 179.99, 52), station("west", -179.99, 52))
        result = corridor_stations(route, stores)
        self.assertEqual([stop.station.id for stop in result], ["east", "west"])
        self.assertAlmostEqual(result[0].milepost_m, 750, places=5)
        self.assertAlmostEqual(result[1].milepost_m, 2250, places=5)
        geometry = route_line(points)["geometry"]
        self.assertEqual(geometry["type"], "MultiLineString")
        self.assertEqual(geometry["coordinates"][0][-1], [180, 52])
        self.assertEqual(geometry["coordinates"][1][0], [-180, 52])

    def test_two_separate_passes_at_one_station_can_both_be_required(self):
        # Both consecutive segments approach the store. Their shared vertex is 200 miles away.
        points = (Point(-100, 40), Point(-88, 40), Point(-100, 40), Point(-100, 40.01))
        distances = tuple(miles * METERS_PER_MILE for miles in (0, 600, 1200, 1201))
        route = Route(points, distances, 60000)
        stores = catalog(station("repeat", -92, 40, price=2))
        candidates = corridor_stations(route, stores)
        self.assertEqual([round(s.milepost_m / METERS_PER_MILE) for s in candidates], [400, 800])
        purchases, tier = plan_with_coverage(candidates, route.length_m)
        self.assertEqual(tier, "mapped_stations")
        self.assertEqual([p.stop.station.id for p in purchases], ["repeat", "repeat"])
        self.assertAlmostEqual(sum(p.gallons for p in purchases), 70.1)

    def test_starting_price_wraps_longitude_and_uses_the_median_when_needed(self):
        stores = catalog(station("over_border", -179.98, 52, 2.8),
                         station("farther", 179.4, 52, 2.4))
        self.assertEqual(starting_price(Point(179.99, 52), stores), (2.8, "nearest_priced_station"))
        self.assertEqual(starting_price(Point(-87.63, 41.88), stores), (3.5, "dataset_median"))

    def test_index_matches_exhaustive_projection_on_200_synthetic_routes(self):
        rng = random.Random(971)
        for trial in range(200):
            with self.subTest(trial=trial):
                lon, lat = rng.uniform(-121, -72), rng.uniform(25, 60)
                points = tuple(Point(lon + i * .015, lat + rng.uniform(-.012, .012)) for i in range(6))
                if trial % 5 == 0:
                    points = points[:3] + (points[2],) + points[3:]
                route = Route(points, tuple(float(i * 1500) for i in range(len(points))), 600)
                stores = catalog(*[
                    station(
                        str(i), lon + rng.uniform(-.026, .10), lat + rng.uniform(-.04, .04),
                        source=("osm_station_match", "osm_exit_estimate", "locality_estimate")[i % 3],
                    )
                    for i in range(24)
                ])
                actual = corridor_stations(route, stores)
                expected = []
                for item in stores.stations:
                    radius = 1.25 if item.location_source == "locality_estimate" else 2
                    cutoff = radius * METERS_PER_MILE
                    # An outside vertex separates two passes even if both adjoining
                    # segments touch the circle. Inspect every segment without the index.
                    groups = {}
                    outside_vertices = 0
                    for i, (a, b) in enumerate(zip(points, points[1:])):
                        if project(item.point, a, a)[0] > cutoff:
                            outside_vertices += 1
                        distance, fraction, _ = project(item.point, a, b)
                        if distance <= cutoff:
                            groups.setdefault(outside_vertices, []).append((distance, i, fraction))
                    for group in groups.values():
                        distance, i, fraction = min(group)
                        access = distance * 1.5
                        if item.location_source == "osm_exit_estimate":
                            access += .5 * METERS_PER_MILE
                        expected.append((item.id, (i + fraction) * 1500, access))
                observed = sorted((s.station.id, s.milepost_m, s.access_m) for s in actual)
                self.assertEqual(len(observed), len(expected))
                for (name, position, access), (want, milepost, detour) in zip(observed, sorted(expected)):
                    self.assertEqual(name, want)
                    self.assertAlmostEqual(position, milepost, places=6)
                    self.assertAlmostEqual(access, detour, places=6)

    def test_tier_fallback_uses_mapped_points_before_estimates(self):
        sources = ("osm_station_match", "osm_exit_estimate", "locality_estimate")
        expected = ("mapped_stations", "includes_exit_estimates", "includes_locality_estimates")
        for source, tier in zip(sources, expected):
            with self.subTest(source=source):
                item = station(source, -88, 41, source=source)
                stops = [StationOnRoute(item, 450 * METERS_PER_MILE, 0, item.point)]
                purchases, selected_tier = plan_with_coverage(stops, 720 * METERS_PER_MILE)
                self.assertEqual(selected_tier, tier)
                self.assertEqual(purchases[0].stop.station.id, source)
        with self.assertRaisesMessage(ApiError, "Known stations cannot cover"):
            plan_with_coverage([], 501 * METERS_PER_MILE)


class CatalogTests(SimpleTestCase):
    def test_median_invalid_rows_and_atomic_csv_replacement(self):
        header = "OPIS Truckstop ID,Truckstop Name,Address,City,State,Retail Price,Latitude,Longitude\n"
        good_row = "7,Example,I-80,Chicago,IL,{},41.8781,-87.6298\n"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "prices.csv"
            path.write_text(header + "".join(good_row.format(price) for price in (2, 2, 4, "NaN"))
                            + "8,Example,A,Toronto,ON,2,43,-79\n")
            with override_settings(FUEL_CSV=path):
                first = load_catalog()
                self.assertEqual(len(first.stations), 1)
                self.assertEqual(first.stations[0].price, 3)
                self.assertIs(load_catalog(), first)
                replacement = path.with_name("replacement.csv")
                replacement.write_text(header + good_row.format(8))
                stat = path.stat()
                os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                replacement.replace(path)
                self.assertEqual(load_catalog().stations[0].price, 8)
                path.write_text("malformed,csv\n")
                with self.assertRaises(ApiError) as caught:
                    load_catalog()
                self.assertEqual(caught.exception.status, 503)
