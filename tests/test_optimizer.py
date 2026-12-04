import itertools
import random
from types import SimpleNamespace

from django.test import SimpleTestCase

from fuelroute.errors import ApiError
from fuelroute.geo import METERS_PER_MILE
from fuelroute.optimizer import StationOnRoute, choose_stops


def stop(mile, price, access=0):
    return StationOnRoute(
        SimpleNamespace(price=price), mile * METERS_PER_MILE, access * METERS_PER_MILE, None
    )


def cost(purchases):
    return sum(purchase.gallons * purchase.stop.station.price for purchase in purchases)


def exhaustive_cost(stops, finish):
    """Small independent oracle: enumerate visited stops, price each fixed tour greedily."""
    best = float("inf")
    options = range(len(stops))
    for count in range(len(stops) + 1):
        for subset in itertools.combinations(options, count):
            tour = [(0, None, 0), *(stops[i] for i in subset), (finish, 0, 0)]
            if any(b[0] - a[0] + a[2] + b[2] > 500 for a, b in zip(tour, tour[1:])):
                continue
            tank = 500
            spend = 0
            for i, (mile, price, access) in enumerate(tour[:-1]):
                if price is not None:
                    distances = [(m - mile + access + d, p) for m, p, d in tour[i + 1:]]
                    target = next((d for d, p in distances if d <= 500 and p < price), 500)
                    gallons = max(0, target - tank) / 10
                    spend += gallons * price
                    tank += gallons * 10
                next_mile, _, next_access = tour[i + 1]
                tank -= next_mile - mile + access + next_access
            best = min(best, spend)
    return best


class OptimalFuelTests(SimpleTestCase):
    def test_exact_range_needs_no_purchase(self):
        self.assertEqual(choose_stops([], 500 * METERS_PER_MILE), [])

    def test_more_expensive_stop_buys_only_enough_to_reach_a_cheaper_stop(self):
        stops = [stop(450, 4), stop(650, 2)]
        purchases = choose_stops(stops, 1020 * METERS_PER_MILE)
        self.assertEqual([p.stop for p in purchases], stops)
        self.assertEqual([round(p.gallons, 5) for p in purchases], [15, 37])
        self.assertAlmostEqual(cost(purchases), 134)

    def test_passing_a_more_expensive_stop_can_save_money(self):
        stops = [stop(300, 2), stop(490, 4), stop(720, 2.5)]
        purchases = choose_stops(stops, 1000 * METERS_PER_MILE)
        self.assertEqual([p.stop for p in purchases], [stops[0], stops[2]])
        self.assertAlmostEqual(cost(purchases), 110)

    def test_off_route_station_beyond_remaining_range_is_not_reachable(self):
        with self.assertRaisesMessage(ApiError, "Known stations cannot cover"):
            choose_stops([stop(498, 2.1, 3)], 700 * METERS_PER_MILE)

    def test_a_low_price_can_be_outweighed_by_detour_fuel(self):
        stops = [stop(480, 3.0), stop(490, 2.99, 3)]
        purchases = choose_stops(stops, 560 * METERS_PER_MILE)
        self.assertEqual([p.stop for p in purchases], [stops[0]])
        self.assertAlmostEqual(cost(purchases), 18)

    def test_matches_exhaustive_fixed_tour_oracle(self):
        generator = random.Random(73)
        for _ in range(100):
            finish = generator.randint(520, 1450)
            specs = [(mile, generator.randint(20, 51) / 10, generator.randint(0, 4))
                     for mile in sorted(generator.sample(range(20, finish - 20), 8))]
            expected = exhaustive_cost(specs, finish)
            stations = [stop(*spec) for spec in specs]
            if expected == float("inf"):
                with self.assertRaises(ApiError):
                    choose_stops(stations, finish * METERS_PER_MILE)
            else:
                self.assertAlmostEqual(cost(choose_stops(stations, finish * METERS_PER_MILE)), expected, places=5)
