from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from fuelroute.errors import ApiError
from fuelroute.geo import Point
from fuelroute.routing import driving_route, parse_route


ORIGIN = Point(-87.63, 41.88)
FINISH = Point(-104.99, 39.74)


def provider_route(points=None, segments=None, duration=100):
    if points is None:
        points = [ORIGIN.geojson(), FINISH.geojson()]
    if segments is None:
        segments = [1500]
    return {
        "routes": [{
            "geometry": {"coordinates": points},
            "legs": [{"annotation": {"distance": segments}}],
            "duration": duration,
        }],
    }


class ProviderTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_malformed_route_matrix_returns_502(self):
        for payload in (
            None, [], {"code": []}, {"routes": []},
            provider_route(points=[[0, 0]]),
            {"routes": [{"geometry": "?", "duration": 0, "legs": []}]},
            {"routes": [{"geometry": "????????!!", "duration": 0, "legs": []}]},
            {"routes": [{"geometry": "~" * 20, "duration": 0, "legs": []}]},
            provider_route(points=[[0, 0], [1, 2, 3]]),
            provider_route(points=[[False, 0], [1, 2]]),
            provider_route(points=[[0, 0], [181, 2]]),
            provider_route(points=[[0, 0], [float("nan"), 2]]),
            provider_route(segments=[]), provider_route(segments=[-1]),
            provider_route(segments=["1500"]), provider_route(segments=[True]),
            provider_route(segments=[float("inf")]),
            provider_route(points=[[0, 0], [1, 2], [2, 3]], segments=[1e308, 1e308]),
            provider_route(duration=None), provider_route(duration=-1),
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ApiError) as caught:
                    parse_route(payload)
                self.assertEqual((caught.exception.status, caught.exception.code), (502, "invalid_route_response"))

    def test_six_decimal_encoding_matches_geojson_points_and_annotations(self):
        points = [[179.98, 52], [-179.98, 51.99965], [-179.9778, 52.000371]]
        payload = provider_route(points=points, segments=[1900.75, 33.45])
        encoded_payload = provider_route(points=points, segments=[1900.75, 33.45])
        encoded_payload["routes"][0]["geometry"] = "_oydbB_mbhvIzT~zeqmTal@ohC"
        self.assertEqual(parse_route(encoded_payload), parse_route(payload))

    @patch("fuelroute.routing.time.sleep")
    @patch("fuelroute.routing.get_json", return_value={"code": "NoSegment"})
    def test_deterministic_no_route_is_cached(self, get_json, sleep):
        for _ in range(3):
            with self.assertRaises(ApiError) as caught:
                driving_route(ORIGIN, FINISH)
            self.assertEqual((caught.exception.status, caught.exception.code), (422, "no_driving_route"))
        get_json.assert_called_once()

    @patch("fuelroute.routing.time.sleep")
    @patch("fuelroute.routing.get_json")
    def test_upstream_failures_allow_immediate_retry(self, get_json, sleep):
        get_json.side_effect = [ApiError(504, "upstream_timeout", "Offline"), provider_route()]
        with self.assertRaisesMessage(ApiError, "Offline"):
            driving_route(ORIGIN, FINISH)
        self.assertEqual(driving_route(ORIGIN, FINISH).length_m, 1500)
        self.assertEqual(get_json.call_count, 2)

    @patch("fuelroute.routing.time.sleep")
    @patch("fuelroute.routing.get_json", return_value=provider_route())
    def test_provider_and_direction_are_both_part_of_cache_key(self, get_json, sleep):
        driving_route(ORIGIN, FINISH)
        driving_route(FINISH, ORIGIN)
        with override_settings(OSRM_URL="https://other.example/route/v1/driving"):
            driving_route(ORIGIN, FINISH)
            driving_route(ORIGIN, FINISH)
        self.assertEqual(get_json.call_count, 3)

    @patch("fuelroute.routing.time.sleep")
    @patch("fuelroute.routing.get_json", return_value=provider_route())
    def test_eight_identical_concurrent_requests_share_route(self, get_json, sleep):
        gate = Barrier(8)

        def request():
            gate.wait(timeout=5)
            return driving_route(ORIGIN, FINISH)

        with ThreadPoolExecutor(max_workers=8) as pool:
            lengths = list(pool.map(lambda _: request().length_m, range(8)))
        self.assertEqual(lengths, [1500] * 8)
        get_json.assert_called_once()
