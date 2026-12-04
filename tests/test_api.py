from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from shapely.geometry import Point as GeometryPoint
from shapely.strtree import STRtree

from fuelroute.errors import ApiError
from fuelroute.geo import METERS_PER_MILE, Point
from fuelroute.routing import parse_route
from fuelroute.stations import Catalog, Station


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
    @patch("fuelroute.planner.load_catalog")
    def test_multi_stop_response_has_markers_and_cached_route(self, catalog, request_json):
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

    def test_provider_geometry_annotation_validation(self):
        bad_route = {
            "routes": [{"geometry": {"coordinates": [[0, 0], [0, 1]]}, "legs": [], "duration": 0}],
        }
        with self.assertRaisesMessage(ApiError, "OSRM returned an incomplete route."):
            parse_route(bad_route)
