from bisect import bisect_right
from dataclasses import dataclass

from .errors import ApiError
from .geo import METERS_PER_MILE

RANGE_MILES = 500
MILES_PER_GALLON = 10
CAPACITY_M = RANGE_MILES * METERS_PER_MILE
METERS_PER_GALLON = MILES_PER_GALLON * METERS_PER_MILE
EPSILON_M = 1e-6


@dataclass(frozen=True, slots=True)
class StationOnRoute:
    station: object
    milepost_m: float
    access_m: float
    route_point: object


@dataclass(frozen=True, slots=True)
class Purchase:
    stop: StationOnRoute
    fuel_m: float
    previous: "Purchase | None"

    @property
    def gallons(self):
        return self.fuel_m / METERS_PER_GALLON


@dataclass(frozen=True, slots=True)
class State:
    cost: float
    count: int
    last: Purchase | None


def rank(state):
    # Treat costs equal to a fraction of a cent as ties.
    return round(state.cost, 8), state.count


def cheaper_purchase(state, fuel_m, stop, incumbent):
    buying = fuel_m > EPSILON_M
    cost = state.cost + fuel_m / METERS_PER_GALLON * stop.station.price if buying else state.cost
    count = state.count + int(buying)
    if incumbent is not None:
        # Keep the same tie rule and allocate a purchase only if it improves the plan.
        difference = cost - incumbent.cost
        if difference > 1e-8:
            return incumbent
        if difference >= -1e-8 and (round(cost, 8), count) >= rank(incumbent):
            return incumbent
    if not buying:
        return state
    return State(cost, count, Purchase(stop, fuel_m, state.last))


def choose_stops(stops, route_m):
    """Minimize en-route spend for ordered route positions and out-and-back access."""
    start = State(0.0, 0, None)
    if route_m <= CAPACITY_M:
        return []

    empty_arrivals = [None] * len(stops)
    # Each full departure stores (position minus inbound access, optimal state).
    full_departures = [(0.0, start)]
    finish = None
    for index, stop in enumerate(stops):
        arrival_m = stop.milepost_m + stop.access_m
        options = []
        if (empty := empty_arrivals[index]) is not None:
            options.append((0.0, empty))
        full_departures = [
            (position_m, state) for position_m, state in full_departures
            if stop.milepost_m - position_m <= CAPACITY_M + EPSILON_M
        ]
        for position_m, state in full_departures:
            remaining_m = CAPACITY_M - (arrival_m - position_m)
            if remaining_m >= -EPSILON_M:
                options.append((max(0.0, remaining_m), state))
        if not options:
            continue

        # Buying to reach any target level t costs state.cost + price * (t - remaining).
        # Prefix minima retain the cheapest eligible arrival for every t.
        options.sort(key=lambda option: option[0])
        levels = []
        prefix_best = []
        price_per_meter = stop.station.price / METERS_PER_GALLON
        best_key = (float("inf"), float("inf"))
        for level, state in options:
            key = (round(state.cost - price_per_meter * level, 8), state.count)
            if key < best_key:
                best_key = key
                best_option = (level, state)
            levels.append(level)
            prefix_best.append(best_option)

        level, state = prefix_best[-1]
        full = cheaper_purchase(state, CAPACITY_M - level, stop, None)
        departure_m = stop.milepost_m - stop.access_m
        full_departures.append((departure_m, full))
        to_finish_m = route_m - departure_m
        if to_finish_m <= CAPACITY_M + EPSILON_M:
            position = bisect_right(levels, to_finish_m + EPSILON_M) - 1
            if position >= 0:
                level, state = prefix_best[position]
                finish = cheaper_purchase(state, to_finish_m - level, stop, finish)
            if finish is None or rank(full) < rank(finish):
                finish = full

        for next_index in range(index + 1, len(stops)):
            next_stop = stops[next_index]
            along_route_m = next_stop.milepost_m - departure_m
            if along_route_m > CAPACITY_M + EPSILON_M:
                break
            required_m = along_route_m + next_stop.access_m
            if required_m > CAPACITY_M + EPSILON_M:
                continue
            position = bisect_right(levels, required_m + EPSILON_M) - 1
            if position >= 0:
                level, state = prefix_best[position]
                empty_arrivals[next_index] = cheaper_purchase(
                    state, required_m - level, stop, empty_arrivals[next_index],
                )

    if finish is None:
        raise ApiError(422, "insufficient_fuel_coverage", "Known stations cannot cover this route with a 500-mile range.")
    purchases = []
    purchase = finish.last
    while purchase is not None:
        purchases.append(purchase)
        purchase = purchase.previous
    return list(reversed(purchases))
