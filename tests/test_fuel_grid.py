from functools import cache
from itertools import product

from django.test import SimpleTestCase

from fuelroute.errors import ApiError
from fuelroute.geo import METERS_PER_MILE
from fuelroute.optimizer import choose_stops
from tests.test_optimizer import cost, stop


def exact_grid_plan(stations, finish):
    """Try every purchase of 0..10 fuel units and every next stop. One unit drives 50 miles."""
    tank_size = 10
    tour = [(0, 0, 0), *stations, (finish, 0, 0)]

    @cache
    def best(index, arrival):
        if index == len(tour) - 1:
            return (0, 0)
        position, price, access = tour[index]
        answer = (float("inf"), 0)
        for buy in range(tank_size - arrival + 1):
            for target in range(index + 1, len(tour)):
                next_position, _, next_access = tour[target]
                remaining = arrival + buy - (next_position - position + access + next_access)
                if remaining >= 0:
                    later_cost, later_count = best(target, remaining)
                    # A fuel unit is five gallons. Prices and costs stay in integer cents.
                    answer = min(answer, (buy * 5 * price + later_cost, int(buy > 0) + later_count))
        return answer

    return best(0, tank_size)


class FuelGridTests(SimpleTestCase):
    def test_every_small_catalog_matches_exact_cost_and_number_of_purchases(self):
        # Cross absent stations, ties, high/low prices and detours with two layouts.
        # The second layout has competing stations at the same position.
        offerings = (None, (199, 0), (199, 1), (409, 0), (409, 2))
        for positions, finish in (((3, 8, 13, 18), 21), ((4, 10, 10, 19), 23)):
            for choices in product(offerings, repeat=len(positions)):
                specs = [(position, *offer) for position, offer in zip(positions, choices) if offer]
                with self.subTest(positions=positions, stations=specs):
                    expected, count = exact_grid_plan(specs, finish)
                    stations = [stop(p * 50, cents / 100, access * 50) for p, cents, access in specs]
                    if expected == float("inf"):
                        with self.assertRaises(ApiError) as error:
                            choose_stops(stations, finish * 50 * METERS_PER_MILE)
                        self.assertEqual(error.exception.code, "insufficient_fuel_coverage")
                    else:
                        purchases = choose_stops(stations, finish * 50 * METERS_PER_MILE)
                        self.assertAlmostEqual(cost(purchases) * 100, expected)
                        self.assertEqual(len(purchases), count)
