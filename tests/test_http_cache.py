import gzip
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.cache import caches
from django.test import SimpleTestCase, override_settings
from django.utils.text import compress_string

from fuelroute.locations import parse_location
from fuelroute.routing import driving_route
from tests.test_routing import FINISH, ORIGIN, provider_route
from fuelroute.planner import TripPlan, plan_trip
from fuelroute.stations import catalog_revision


URL = "/api/v1/routes/"
REQUEST = {"start": "Chicago, IL", "finish": "Chicago, IL"}


class TripResponseCacheTests(SimpleTestCase):
    def setUp(self):
        caches["trip_responses"].clear()

    @patch("fuelroute.routing.time.sleep")
    @patch("fuelroute.routing.get_json", return_value=provider_route())
    def test_evicting_responses_preserves_route_and_geocoder_entries(self, provider, sleep):
        route_cache = caches["default"]
        geocode_cache = caches["geocodes"]
        response_cache = caches["trip_responses"]
        route_cache.clear()
        first = driving_route(ORIGIN, FINISH)
        geocode_cache.set("fixture-address", "coordinates")
        for i in range(30):
            response_cache.set(f"response-{i}", b"json")
        response_cache.clear()
        self.assertEqual(driving_route(ORIGIN, FINISH), first)
        provider.assert_called_once()
        self.assertEqual(geocode_cache.get("fixture-address"), "coordinates")

    def test_hits_work_with_and_without_gzip_and_reload_replaced_prices(self):
        fields = "OPIS Truckstop ID,Truckstop Name,Address,City,State,Retail Price,Latitude,Longitude\n"
        station = "7,Example,I-80,Chicago,IL,{},41.8781,-87.6298\n"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "prices.csv"
            path.write_text(fields + station.format("3.00"))
            with override_settings(FUEL_CSV=path), patch("fuelroute.views.plan_trip", wraps=plan_trip) as plan:
                original = self.client.post(URL, REQUEST, content_type="application/json")
                self.assertEqual(original.status_code, 200)
                self.assertEqual(original.json()["fuel"]["opening_fuel_price_per_gallon_usd"], 3.0)
                compressed = self.client.post(
                    URL, REQUEST, content_type="application/json", headers={"Accept-Encoding": "gzip"},
                )
                self.assertEqual(compressed["Content-Encoding"], "gzip")
                self.assertIn("Accept-Encoding", compressed["Vary"])
                self.assertEqual(gzip.decompress(compressed.content), original.content)
                self.assertIn("Server-Timing", compressed)
                plan.assert_called_once()

                stat = path.stat()
                replacement = path.with_name("new_prices.csv")
                replacement.write_text(fields + station.format("4.00"))
                os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                replacement.replace(path)
                changed = self.client.post(URL, REQUEST, content_type="application/json")
                self.assertEqual(changed.json()["fuel"]["opening_fuel_price_per_gallon_usd"], 4.0)
                self.assertEqual(plan.call_count, 2)

                path.unlink()
                missing = self.client.post(URL, REQUEST, content_type="application/json")
                self.assertEqual(missing.status_code, 503)
                self.assertEqual(missing.json()["error"]["code"], "fuel_data_unavailable")

    def test_gzip_reuses_compression_and_pads_each_response(self):
        caches["trip_gzip"].clear()
        plain = self.client.post(URL, REQUEST, content_type="application/json")
        with (
            patch("fuelroute.middleware.randbelow", side_effect=[4, 12]),
            patch("fuelroute.middleware.compress_string", wraps=compress_string) as compress,
        ):
            compressed = [self.client.post(
                URL, REQUEST, content_type="application/json", headers={"Accept-Encoding": "gzip"},
            ) for _ in range(2)]
        compress.assert_called_once()
        for response in compressed:
            self.assertEqual(response["Content-Encoding"], "gzip")
            self.assertIn("Accept-Encoding", response["Vary"])
            self.assertEqual(gzip.decompress(response.content), plain.content)
            self.assertEqual(int(response["Content-Length"]), len(response.content))
        self.assertEqual(len(compressed[1].content) - len(compressed[0].content), 8)
        self.assertEqual(self.client.post(URL, REQUEST, content_type="application/json").content, plain.content)

    def test_trip_cache_cannot_outlive_route(self):
        with (
            patch("fuelroute.views.monotonic", return_value=100),
            patch("fuelroute.views.plan_trip", return_value=TripPlan({}, catalog_revision(), 109)),
            patch.object(caches["trip_responses"], "set", wraps=caches["trip_responses"].set) as store,
        ):
            self.client.post(URL, REQUEST, content_type="application/json")
        self.assertEqual(store.call_args.kwargs["timeout"], 9)

    def test_expired_route_or_mismatched_catalog_is_not_cached(self):
        for revision, expires in ((catalog_revision(), 100), (None, None)):
            with self.subTest(expires=expires):
                with (
                    patch("fuelroute.views.monotonic", return_value=100),
                    patch("fuelroute.views.plan_trip", return_value=TripPlan({}, revision, expires)) as plan,
                ):
                    for _ in range(2):
                        response = self.client.post(URL, REQUEST, content_type="application/json")
                        self.assertEqual(response.status_code, 200)
                    self.assertEqual(plan.call_count, 2)

    def test_large_response_remains_available_without_entering_the_cache(self):
        with patch("fuelroute.views.plan_trip", return_value=TripPlan(
            {"payload": "x" * 1024 * 1024}, catalog_revision(), None,
        )) as plan:
            for _ in range(2):
                result = self.client.post(URL, REQUEST, content_type="application/json")
                self.assertEqual(result.status_code, 200)
                self.assertGreater(len(result.content), 1024 * 1024)
            self.assertEqual(plan.call_count, 2)

    def test_provider_and_location_labels_are_part_of_cache_identity(self):
        start = parse_location("Chicago, IL")
        coordinate = {"lon": start.point.lon, "lat": start.point.lat}
        with patch("fuelroute.views.plan_trip", wraps=plan_trip) as plan:
            self.client.post(URL, REQUEST, content_type="application/json")
            same_point = self.client.post(URL, {**REQUEST, "finish": coordinate}, content_type="application/json")
            self.assertEqual(same_point.json()["finish"]["source"], "coordinates")
            with override_settings(OSRM_URL="https://routing.example/route/v1/driving"):
                self.client.post(URL, REQUEST, content_type="application/json")
            self.assertEqual(plan.call_count, 3)
