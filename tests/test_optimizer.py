import itertools
import random
from types import SimpleNamespace

from django.test import SimpleTestCase

from fuelroute.errors import ApiError
from fuelroute.geo import METERS_PER_MILE
from fuelroute.optimizer import CAPACITY_M, StationOnRoute, choose_stops


def stop(mile, price, access=0):
    return StationOnRoute(
        SimpleNamespace(price=price), mile * METERS_PER_MILE, access * METERS_PER_MILE, None
    )


def cost(purchases):
    return sum(purchase.gallons * purchase.stop.station.price for purchase in purchases)


def exhaustive_cost(stops, finish):
    """Small independent oracle: enumerate visited stops, price each fixed tour greedily."""
    return min(
        fixed_tour_cost([stops[i] for i in subset], finish)
        for count in range(len(stops) + 1)
        for subset in itertools.combinations(range(len(stops)), count)
    )


def fixed_tour_cost(stops, finish):
    tour = [(0, None, 0), *stops, (finish, 0, 0)]
    legs = [b[0] - a[0] + a[2] + b[2] for a, b in zip(tour, tour[1:])]
    if any(leg > 500 for leg in legs):
        return float("inf")
    tank = 500
    spend = 0
    for i, leg in enumerate(legs):
        price = tour[i][1]
        if price is not None:
            distance = 0
            target = 500
            for j in range(i, len(legs)):
                distance += legs[j]
                if distance > 500:
                    break
                if tour[j + 1][1] < price:
                    target = distance
                    break
            gallons = max(0, target - tank) / 10
            spend += gallons * price
            tank += gallons * 10
        tank -= leg
        assert tank >= 0
    return spend


class OptimalFuelTests(SimpleTestCase):
    def test_fixed_tour_oracle_counts_intermediate_detours(self):
        # The middle station is compulsory for this fixed tour, even if we buy nothing.
        self.assertEqual(fixed_tour_cost([(450, 2, 0), (520, 4, 10), (620, 1, 0)], 750), 41)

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

    def test_equal_prices_prefer_fewer_purchases(self):
        stops = [stop(300, 3), stop(450, 3), stop(650, 3)]
        purchases = choose_stops(stops, 800 * METERS_PER_MILE)
        self.assertEqual(len(purchases), 1)
        self.assertAlmostEqual(cost(purchases), 90)

    def test_more_choices_and_lower_prices_cannot_increase_cost_on_fractional_routes(self):
        for seed in range(32):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                finish = rng.uniform(1200, 2200)
                # These stops ensure every original route is feasible.
                specs = [(mile, rng.uniform(2, 6), rng.uniform(0, 3)) for mile in range(300, int(finish), 300)]
                extra = [(rng.uniform(0, finish), rng.uniform(2, 6), rng.uniform(0, 3)) for _ in range(60)]

                def solve(rows):
                    purchases = choose_stops([stop(*s) for s in sorted(rows)], finish * METERS_PER_MILE)
                    self.assert_feasible(purchases, finish * METERS_PER_MILE)
                    return cost(purchases)

                baseline = solve(specs)
                combined = specs + extra
                expanded = solve(combined)
                self.assertLessEqual(expanded, baseline + 1e-7)
                discounted = [(m, p * .8 if i % 3 == 0 else p, a) for i, (m, p, a) in enumerate(combined)]
                self.assertLessEqual(solve(discounted), expanded + 1e-7)
                self.assertAlmostEqual(solve([(m, p * 1.37, a) for m, p, a in combined]), expanded * 1.37)

    def test_fractional_access_straddles_range_limit(self):
        for access in (.2499, .25):
            purchases = choose_stops([stop(499.75, 3, access)], 600 * METERS_PER_MILE)
            self.assert_feasible(purchases, 600 * METERS_PER_MILE)
        with self.assertRaises(ApiError) as caught:
            choose_stops([stop(499.75, 3, .2501)], 600 * METERS_PER_MILE)
        self.assertEqual(caught.exception.code, "insufficient_fuel_coverage")

    def test_matches_exhaustive_fixed_tour_oracle(self):
        generator = random.Random(73)
        scenarios = (
            "mixed prices", "uniform prices", "ascending prices", "descending prices",
            "repeated positions", "tight clusters", "wide gaps", "large access detours",
            "range boundary", "many cheap stations", "high price contrast", "late stations",
        )
        for scenario in scenarios:
            for trial in range(100):
                finish, specs = randomized_trip(generator, scenario)
                with self.subTest(scenario=scenario, trial=trial):
                    expected = exhaustive_cost(specs, finish)
                    stations = [stop(*spec) for spec in specs]
                    if expected == float("inf"):
                        with self.assertRaises(ApiError):
                            choose_stops(stations, finish * METERS_PER_MILE)
                        continue
                    purchases = choose_stops(stations, finish * METERS_PER_MILE)
                    self.assertAlmostEqual(cost(purchases), expected, places=5)
                    self.assert_feasible(purchases, finish * METERS_PER_MILE)

    def assert_feasible(self, purchases, length):
        tank = CAPACITY_M
        departure = 0
        for purchase in purchases:
            stop = purchase.stop
            tank -= stop.milepost_m - departure + stop.access_m
            self.assertGreaterEqual(tank, -1e-5)
            self.assertGreater(purchase.fuel_m, 0)
            tank += purchase.fuel_m
            self.assertLessEqual(tank, CAPACITY_M + 1e-5)
            departure = stop.milepost_m - stop.access_m
        self.assertGreaterEqual(tank - (length - departure), -1e-5)


def randomized_trip(rng, scenario):
    finish = rng.randint(520, 1450)
    miles = sorted(rng.sample(range(20, finish - 20), 8))
    prices = [rng.randint(20, 51) / 10 for _ in miles]
    detours = [rng.randint(0, 4) for _ in miles]
    if scenario == "uniform prices":
        prices = [3.5] * len(miles)
    elif scenario == "ascending prices":
        prices.sort()
    elif scenario == "descending prices":
        prices.sort(reverse=True)
    elif scenario == "repeated positions":
        miles = sorted(rng.choices(miles, k=len(miles)))
    elif scenario == "tight clusters":
        midpoint = rng.randint(80, finish - 80)
        miles = sorted(rng.sample(range(midpoint - 40, midpoint + 40), len(miles)))
    elif scenario == "wide gaps":
        finish = 1300
        miles = sorted(rng.sample(range(100, 440), 4) + rng.sample(range(920, 1250), 4))
    elif scenario == "large access detours":
        detours = [rng.randint(0, 27) for _ in miles]
    elif scenario == "range boundary":
        finish = rng.choice([499, 500, 501, 999, 1000, 1001])
        miles = sorted(rng.sample(range(20, finish - 20), 7) + [min(finish - 1, 500)])
        detours[miles.index(min(finish - 1, 500))] = 0
    elif scenario == "many cheap stations":
        prices = [rng.choice([2.25, 2.25, 3.75]) for _ in miles]
    elif scenario == "high price contrast":
        prices = [rng.choice([1.50, 6.25, 9.50]) for _ in miles]
    elif scenario == "late stations":
        miles = sorted(rng.sample(range(finish - 170, finish - 20), len(miles)))
    return finish, list(zip(miles, prices, detours))
