import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from shapely.geometry import Point as GeometryPoint
from shapely.strtree import STRtree

from fuelroute.errors import ApiError
from fuelroute.geo import METERS_PER_MILE, Point
from fuelroute.locations import Location
from fuelroute.planner import plan_trip
from fuelroute.routing import Route, parse_route
from fuelroute.stations import Catalog, Station
from tests.test_upstream import response as upstream_response


URL = "/api/v1/routes/"
ORIGIN = Point(-87.63, 41.88)
END = Point(-104.99, 39.74)


class RouteApiTests(SimpleTestCase):
    def test_invalid_payload_and_media_type(self):
        self.assertEqual(self.client.get(URL).status_code, 405)
        self.assertEqual(self.client.post(URL, {}).status_code, 415)
        self.assertEqual(self.client.post(URL, "{", content_type="application/json").json()["error"]["code"], "invalid_json")
        self.assertEqual(self.client.post(URL, {"start": "Chicago, IL"}, content_type="application/json").status_code, 400)

    def test_canada_endpoint_is_rejected_before_routing(self):
        response = self.client.post(URL, {"start": "Chicago, IL", "finish": {"lat": 43.65, "lon": -79.38}},
                                    content_type="application/json")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "outside_usa")

    @patch("fuelroute.routing.get_json")
    @patch("fuelroute.planner.prepare_catalog", return_value=None)
    @patch("fuelroute.planner.load_catalog")
    def test_multi_stop_response_has_markers_and_cached_route(self, catalog, prepare_catalog, request_json):
        cache.clear()
        locations = [ORIGIN, Point(-93.4, 41.2), Point(-99.0, 40.5), END]
        request_json.return_value = {
            "code": "Ok",
            "routes": [{
                "geometry": {"coordinates": [point.geojson() for point in locations]},
                "legs": [{"annotation": {"distance": [420 * METERS_PER_MILE] * 3}}],
                "duration": 60_000,
            }],
        }
        stations = tuple(
            Station(str(i), f"Stop {i}", "I-80", "Test", "IA", price, point, "osm_station_match")
            for i, (price, point) in enumerate(zip([3.0, 4.0], locations[1:-1]))
        )
        catalog.return_value = Catalog(stations, STRtree([GeometryPoint(s.point.geojson()) for s in stations]),
                                       3.5, "sample_prices", {"osm_station_match": 2})
        payload = {
            "start": {"lat": ORIGIN.lat, "lon": ORIGIN.lon},
            "finish": {"lat": END.lat, "lon": END.lon},
        }
        for _ in range(2):
            response = self.client.post(URL, payload, content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content)
            data = response.json()
            self.assertEqual(data["trip"]["stop_count"], 2)
            self.assertLessEqual(data["trip"]["max_leg_miles"], 500)
            self.assertEqual(data["fuel"]["gallons_consumed"], 126.0)
            self.assertEqual(data["fuel"]["en_route_fuel_spend_usd"], "262.00")
            features = data["map"]["features"]
            self.assertEqual(features[0]["geometry"]["type"], "LineString")
            self.assertEqual(sum(feature["properties"]["kind"] == "fuel" for feature in features), 2)
        request_json.assert_called_once()

    @override_settings(FUEL_CSV=settings.DATA_DIR / "sample-prices.csv")
    def test_same_endpoint_requires_zero_fuel(self):
        response = self.client.post(URL, {"start": "Chicago, IL", "finish": "Chicago, IL"},
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["fuel"]["estimated_total_fuel_cost_usd"], "0.00")

    @override_settings(FUEL_CSV=settings.DATA_DIR / "sample-prices.csv")
    def test_two_street_addresses_use_three_transport_calls_and_repeat_uses_zero(self):
        request = {"start": "100 Main St, Chicago, IL", "finish": "200 Lake St, Chicago, IL"}
        points = {request["start"]: [-87.63, 41.88], request["finish"]: [-87.62, 41.89]}
        calls = []

        def provider(http_request, **kwargs):
            url = urlsplit(http_request.full_url)
            if url.hostname == urlsplit(settings.CENSUS_URL).hostname:
                address, = parse_qs(url.query)["address"]
                lon, lat = points[address]
                calls.append(address)
                payload = {"result": {"addressMatches": [{
                    "matchedAddress": address, "addressComponents": {"state": "IL"},
                    "coordinates": {"x": lon, "y": lat},
                }]}}
            else:
                self.assertEqual(url.hostname, urlsplit(settings.OSRM_URL).hostname)
                calls.append("route")
                payload = {"code": "Ok", "routes": [{
                    "geometry": {"coordinates": list(points.values())}, "duration": 180,
                    "legs": [{"annotation": {"distance": [1609.344]}}],
                }]}
            return upstream_response(json.dumps(payload).encode())

        with patch("fuelroute.upstream.urlopen", side_effect=provider), patch("fuelroute.routing.time.sleep"):
            for _ in range(2):
                result = self.client.post(URL, request, content_type="application/json")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()["trip"]["route_miles"], 1)
                self.assertEqual(calls, [request["start"], request["finish"], "route"])

    def test_cold_catalog_build_starts_while_routing_is_pending(self):
        started = Event()
        catalog = Catalog((), STRtree([]), 3.5, "test", {})
        route = Route((ORIGIN, END), (0.0, 100.0), 25.0)

        def build_catalog():
            started.set()
            return catalog

        def get_route(start, finish):
            self.assertTrue(started.wait(timeout=5))
            return route

        with (
            patch("fuelroute.stations.read_catalog") as read_catalog,
            patch("fuelroute.stations.load_catalog", side_effect=build_catalog),
            patch("fuelroute.planner.driving_route", side_effect=get_route),
        ):
            read_catalog.cache_info.return_value = SimpleNamespace(currsize=0)
            result = plan_trip(Location(ORIGIN, "Start", "test"), Location(END, "Finish", "test")).payload
        self.assertEqual(result["data"]["prices"], "test")
        self.assertEqual(result["trip"]["stop_count"], 0)

    def test_receipt_rounds_half_cents_after_pricing_the_purchase(self):
        point = Point(-93, 41)
        item = Station("7", "Test", "", "Test", "IA", 2.01, point, "csv_coordinates")
        catalog = Catalog((item,), STRtree([GeometryPoint(point.geojson())]), 2.01, "test", {})
        request = {"start": {"lat": ORIGIN.lat, "lon": ORIGIN.lon}, "finish": {"lat": END.lat, "lon": END.lon}}
        for route_miles, en_route, total in (
            (504.99999, "1.00", "101.50"), (505, "1.01", "101.51"), (505.00001, "1.01", "101.51"),
        ):
            with self.subTest(route_miles=route_miles):
                route = Route((ORIGIN, point, END), (0, 450 * METERS_PER_MILE, route_miles * METERS_PER_MILE), 32000)
                with (
                    patch("fuelroute.planner.driving_route", return_value=route),
                    patch("fuelroute.planner.prepare_catalog", return_value=None),
                    patch("fuelroute.planner.load_catalog", return_value=catalog),
                ):
                    result = self.client.post(URL, request, content_type="application/json").json()
                self.assertEqual(result["fuel_stops"][0]["cost_usd"], en_route)
                self.assertEqual(result["fuel"]["en_route_fuel_spend_usd"], en_route)
                self.assertEqual(result["fuel"]["estimated_total_fuel_cost_usd"], total)

    def test_provider_geometry_annotation_validation(self):
        bad_route = {
            "routes": [{"geometry": {"coordinates": [[0, 0], [0, 1]]}, "legs": [], "duration": 0}],
        }
        with self.assertRaisesMessage(ApiError, "OSRM returned an incomplete route."):
            parse_route(bad_route)
