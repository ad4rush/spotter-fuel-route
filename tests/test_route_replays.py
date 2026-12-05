import csv
import gzip
import json
from collections import defaultdict
from pathlib import Path
from statistics import median
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.core.cache import caches
from django.test import SimpleTestCase, override_settings

from fuelroute.geo import Point, distance_m


FIXTURES = Path(__file__).with_name("fixtures") / "osrm-replay.json.gz"
SAMPLE = settings.DATA_DIR / "sample-prices.csv"
ASSESSMENT = settings.DATA_DIR / "fuel-prices-for-be-assessment.csv"
LONG_ROUTE_HOLDOUTS = {
    "new_england_to_tennessee", "texas_to_oklahoma", "nevada_to_colorado", "dakotas_to_lake_superior",
}
DISCONNECTED = {"disconnected", "hawaii_interisland"}
ASSESSMENT_GAPS = {"west_coast", "alaska_gap", "california_south"}
ADDRESS = {
    "addressComponents": {"state": "DC"},
    "coordinates": {"x": -77.035189, "y": 38.898703},
    "matchedAddress": "1600 PENNSYLVANIA AVE NW, WASHINGTON, DC, 20500",
}


class RouteReplayTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with gzip.open(FIXTURES, "rt", encoding="utf-8") as source:
            cls.cases = json.load(source)

    def test_public_sample_routes(self):
        self.check_routes(SAMPLE, "sample_prices", set())

    @skipUnless(ASSESSMENT.is_file(), "Place the original assessment CSV in data/ to replay its prices")
    def test_assessment_routes(self):
        self.check_routes(ASSESSMENT, "supplied_prices", ASSESSMENT_GAPS)

    def check_routes(self, path, dataset, gaps):
        prices = defaultdict(set)
        with path.open(encoding="utf-8-sig", newline="") as source:
            for row in csv.DictReader(source):
                key = (row["OPIS Truckstop ID"].strip(), row["City"].strip().casefold(), row["State"].strip())
                prices[key].add(float(row["Retail Price"]))

        self.assertTrue(LONG_ROUTE_HOLDOUTS.issubset(self.cases))
        self.assertEqual(len(self.cases), 42)
        for name, case in self.cases.items():
            with self.subTest(dataset=dataset, route=name), override_settings(FUEL_CSV=path):
                for cache in caches.all():
                    cache.clear()
                with (
                    patch("fuelroute.routing.get_json", return_value=case["routing"]) as router,
                    patch("fuelroute.locations.get_json", return_value={"result": {"addressMatches": [ADDRESS]}}) as census,
                    patch("fuelroute.routing.time.sleep"),
                ):
                    response = self.client.post("/api/v1/routes/", case["request"], content_type="application/json")
                    again = self.client.post("/api/v1/routes/", case["request"], content_type="application/json")
                self.assertEqual((again.status_code, again.content), (response.status_code, response.content))
                self.assertEqual(router.call_count, 0 if name == "same_point" else 1)
                self.assertEqual(census.call_count, int(name == "street_address"))
                result = response.json()
                if name in DISCONNECTED or name in gaps:
                    self.assertEqual(response.status_code, 422, result)
                    expected = "no_driving_route" if name in DISCONNECTED else "insufficient_fuel_coverage"
                    self.assertEqual(result["error"]["code"], expected)
                    continue
                self.assertEqual(response.status_code, 200, result.get("error"))
                self.assertEqual(result["data"]["prices"], dataset)
                if router.called:
                    url = urlsplit(router.call_args.args[0])
                    coordinates = url.path.rsplit("/", 1)[1].split(";")
                    query = parse_qs(url.query)
                    self.assertEqual(query["annotations"], ["distance"])
                    self.assertEqual(query["geometries"], ["polyline6"])
                    for name_in_response, encoded in zip(("start", "finish"), coordinates, strict=True):
                        endpoint = result[name_in_response]
                        requested = list(map(float, encoded.split(",")))
                        self.assertEqual(requested, endpoint["coordinates"])
                        self.assertLessEqual(distance_m(Point(*requested), Point(*endpoint["road_coordinates"])), 5001)
                segments = case["routing"]["routes"][0]["legs"][0]["annotation"]["distance"]
                route_miles = sum(segments) / 1609.344
                self.assertAlmostEqual(result["trip"]["route_miles"], route_miles, delta=.00051)
                if name in LONG_ROUTE_HOLDOUTS:
                    self.assertGreater(route_miles, 500)
                    self.assertTrue(result["fuel_stops"])
                self.check_receipt_and_map(result, prices, route_miles)

    def check_receipt_and_map(self, result, prices, route_miles):
        trip, stops, fuel = result["trip"], result["fuel_stops"], result["fuel"]
        features = result["map"]["features"]
        self.assertEqual(result["map"]["type"], "FeatureCollection")
        self.assertEqual(features[0]["properties"]["kind"], "route")
        line = features[0]["geometry"]
        paths = [line["coordinates"]] if line["type"] == "LineString" else line["coordinates"]
        self.assertEqual(paths[0][0], result["start"]["road_coordinates"])
        self.assertEqual(paths[-1][-1], result["finish"]["road_coordinates"])
        for endpoint in ("start", "finish"):
            marker, = [f for f in features if f["properties"]["kind"] == endpoint]
            self.assertEqual(marker["geometry"]["coordinates"], result[endpoint]["road_coordinates"])
        markers = [f for f in features if f["properties"]["kind"] == "fuel"]
        self.assertEqual(len(markers), len(stops))
        self.assertEqual(trip["stop_count"], len(stops))

        tank = 50
        last_mile = last_access = paid = detours = receipt_tolerance = 0
        legs = []
        for seq, (stop, marker) in enumerate(zip(stops, markers), start=1):
            self.assertEqual(marker["properties"], {"kind": "fuel", **stop})
            self.assertEqual(marker["geometry"]["coordinates"], stop["coordinates"])
            self.assertEqual(stop["sequence"], seq)
            mile = stop["route_mile"]
            access = stop["estimated_round_trip_detour_miles"] / 2
            self.assertGreaterEqual(mile, last_mile)
            leg = mile - last_mile + last_access + access
            legs.append(leg)
            self.assertAlmostEqual(leg, stop["leg_miles"], delta=.002)
            arrival = tank - leg / 10
            self.assertGreaterEqual(arrival, -.00025)
            self.assertAlmostEqual(arrival, stop["arrival_fuel_gallons"], delta=.00025)
            gallons = stop["gallons_purchased"]
            self.assertGreaterEqual(gallons, 0)  # Four displayed decimals can round a tiny purchase to zero.
            tank = stop["departure_fuel_gallons"]
            self.assertAlmostEqual(tank, arrival + gallons, delta=.0003)
            self.assertLessEqual(tank, 50)
            price = median(prices[stop["station_id"], stop["city"].casefold(), stop["state"]])
            self.assertEqual(stop["price_per_gallon_usd"], price)
            amount = gallons * price
            paid += amount
            receipt_tolerance += price * .00005
            self.assertAlmostEqual(float(stop["cost_usd"]), amount, delta=.005001 + price * .00005)
            detours += access * 2
            last_mile, last_access = mile, access

        final_leg = route_miles - last_mile + last_access
        legs.append(final_leg)
        self.assertAlmostEqual(trip["final_leg_miles"], final_leg, delta=.002)
        self.assertAlmostEqual(trip["max_leg_miles"], max(legs), delta=.002)
        self.assertLessEqual(max(legs), 500.002)
        remaining = tank - final_leg / 10
        self.assertGreaterEqual(remaining, -.00025)
        self.assertAlmostEqual(remaining, fuel["gallons_remaining"], delta=.00025)
        distance_tolerance = .00051 * (len(stops) + 1)
        driving = route_miles + detours
        self.assertAlmostEqual(trip["estimated_driving_miles"], driving, delta=distance_tolerance)
        self.assertAlmostEqual(fuel["gallons_consumed"], driving / 10, delta=distance_tolerance / 10 + .00005)
        bought = sum(s["gallons_purchased"] for s in stops)
        self.assertAlmostEqual(fuel["gallons_purchased_en_route"], bought, delta=.000051 * (len(stops) + 1))
        self.assertAlmostEqual(float(fuel["en_route_fuel_spend_usd"]), paid, delta=.005001 + receipt_tolerance)
        opening = min(driving / 10, 50) * fuel["opening_fuel_price_per_gallon_usd"]
        self.assertAlmostEqual(float(fuel["estimated_total_fuel_cost_usd"]), opening + paid,
                               delta=.005001 + receipt_tolerance)
