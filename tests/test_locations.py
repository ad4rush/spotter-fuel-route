from unittest.mock import patch

from django.core.cache import caches
from django.test import SimpleTestCase

from fuelroute.errors import ApiError
from fuelroute.locations import parse_location


class LocationTests(SimpleTestCase):
    def setUp(self):
        caches["geocodes"].clear()

    def test_successful_local_formats(self):
        for value, source in (
            ("Chicago, IL", "geonames_place"),
            ("  New York   NY  ", "geonames_place"),
            ("Washington, D.C.", "geonames_place"),
            ("St. Louis, MO", "geonames_place"),
            ("Anchorage, AK", "geonames_place"),
            ("Honolulu, HI", "geonames_place"),
            ("02108", "geonames_zip"),
            ("98101-1234", "geonames_zip"),
            ("41.8781,-87.6298", "coordinates"),
            ({"lat": 41.8781, "lon": -87.6298}, "coordinates"),
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_location(value).source, source)

    def test_invalid_and_ambiguous_location_matrix(self):
        for value, status, code in (
            (None, 400, "invalid_location"),
            ("", 400, "invalid_location"),
            ([], 400, "invalid_location"),
            ({"lat": 1}, 400, "invalid_location"),
            ({"lat": True, "lon": -87}, 400, "invalid_location"),
            ({"lat": "41.8", "lon": -87}, 400, "invalid_location"),
            ({"lat": 91, "lon": -87}, 400, "invalid_location"),
            ({"lat": 40, "lon": -181}, 400, "invalid_location"),
            ({"lat": float("nan"), "lon": -87}, 400, "invalid_location"),
            ("Toronto, ON", 422, "location_not_found"),
            ({"lat": 43.65, "lon": -79.38}, 422, "outside_usa"),
            ({"lat": 19.43, "lon": -99.13}, 422, "outside_usa"),
            ({"lat": 18.46, "lon": -66.10}, 422, "outside_usa"),
            ({"lat": 30, "lon": -40}, 422, "outside_usa"),
            ("Springfield", 422, "ambiguous_location"),
            ("00000", 422, "location_not_found"),
            ("x" * 251, 400, "invalid_location"),
        ):
            with self.subTest(value=value):
                with self.assertRaises(ApiError) as caught:
                    parse_location(value)
                self.assertEqual((caught.exception.status, caught.exception.code), (status, code))

    @patch("fuelroute.locations.get_json")
    def test_valid_street_address_is_cached_without_cache_key_warnings(self, get_json):
        get_json.return_value = {"result": {"addressMatches": [{
            "matchedAddress": "1600 PENNSYLVANIA AVE NW, WASHINGTON, DC, 20502",
            "addressComponents": {"state": "DC"},
            "coordinates": {"x": -77.0354, "y": 38.898},
        }]}}
        loc = parse_location("1600 Pennsylvania Ave NW, Washington, DC")
        self.assertEqual(loc.source, "census_address")
        self.assertEqual(parse_location("1600 PENNSYLVANIA AVE NW, WASHINGTON, DC"), loc)
        get_json.assert_called_once()

    @patch("fuelroute.locations.get_json")
    def test_geocoder_malformed_unknown_and_ambiguous_responses(self, get_json):
        match = {"addressComponents": {"state": "DC"}, "coordinates": {"x": -77.0, "y": 38.9},
                 "matchedAddress": "1600 PENNSYLVANIA AVE NW"}
        for name, payload, status, code in (
            ("missing data", {}, 502, "invalid_geocoder_response"),
            ("empty array", [], 502, "invalid_geocoder_response"),
            ("invalid list", {"result": {"addressMatches": {}}}, 502, "invalid_geocoder_response"),
            ("missing coordinates", {"result": {"addressMatches": [
                {"addressComponents": {"state": "DC"}},
            ]}}, 502, "invalid_geocoder_response"),
            ("bad coordinates", {"result": {"addressMatches": [
                {**match, "coordinates": {"x": 190, "y": 40}},
            ]}}, 502, "invalid_geocoder_response"),
            ("no matches", {"result": {"addressMatches": []}}, 422, "location_not_found"),
            ("ambiguous", {"result": {"addressMatches": [match, match]}}, 422, "ambiguous_location"),
        ):
            with self.subTest(name=name):
                get_json.return_value = payload
                with self.assertRaises(ApiError) as caught:
                    parse_location("1600 Pennsylvania Ave NW, Washington, DC")
                self.assertEqual((caught.exception.status, caught.exception.code), (status, code))
