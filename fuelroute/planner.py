from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from .errors import ApiError
from .geo import METERS_PER_MILE
from .optimizer import CAPACITY_M, METERS_PER_GALLON, MILES_PER_GALLON, RANGE_MILES, choose_stops
from .routing import driving_route
from .stations import ACCESS_MULTIPLIER, corridor_stations, load_catalog, prepare_catalog, starting_price


@dataclass(frozen=True, slots=True)
class TripPlan:
    payload: dict
    catalog_revision: tuple | None
    route_expires_at: float | None


def fuel_charge(gallons, price):
    # Establish a billing quantity before multiplying. Meter arithmetic can leave
    # 0.5 gallons a few floating-point units either side of the half-cent boundary.
    quantity = Decimal(str(gallons)).quantize(Decimal("0.000000001"), rounding=ROUND_HALF_UP)
    return quantity * Decimal(str(price))


def usd(value):
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def miles(meters):
    return round(meters / METERS_PER_MILE, 3)


def endpoint_result(location, snapped):
    return {
        "label": location.label,
        "source": location.source,
        "coordinates": location.point.geojson(),
        "road_coordinates": snapped.geojson(),
    }


def feature(geometry_type, coordinates, /, **properties):
    return {
        "type": "Feature",
        "geometry": {"type": geometry_type, "coordinates": coordinates},
        "properties": properties,
    }


def route_line(points):
    """Split at the antimeridian so map clients do not draw a trans-world segment."""
    lines = [[points[0].geojson()]]
    for first, second in zip(points, points[1:]):
        delta = second.lon - first.lon
        if abs(delta) > 180:
            border = 180 if first.lon > 0 else -180
            wrapped = second.lon + 2 * border
            fraction = (border - first.lon) / (wrapped - first.lon) if wrapped != first.lon else 0
            lat = first.lat + fraction * (second.lat - first.lat)
            lines[-1].append([border, lat])
            lines.append([[-border, lat]])
        lines[-1].append(second.geojson())
    if len(lines) == 1:
        return feature("LineString", lines[0], kind="route")
    return feature("MultiLineString", lines, kind="route")


def plan_with_coverage(candidates, route_m):
    for tier, excluded in (
        ("mapped_stations", {"osm_exit_estimate", "locality_estimate"}),
        ("includes_exit_estimates", {"locality_estimate"}),
        ("includes_locality_estimates", set()),
    ):
        stations = [stop for stop in candidates if stop.station.location_source not in excluded]
        try:
            return choose_stops(stations, route_m), tier
        except ApiError as exc:
            if exc.code != "insufficient_fuel_coverage" or not excluded:
                raise


def plan_trip(start, finish):
    pending_catalog = prepare_catalog()
    route = driving_route(start.point, finish.point)
    catalog = pending_catalog.result() if pending_catalog is not None else load_catalog()
    candidates = corridor_stations(route, catalog) if route.length_m > CAPACITY_M else []
    purchases, coverage = plan_with_coverage(candidates, route.length_m)
    features = [route_line(route.points)]
    for kind, location, point in (
        ("start", start, route.points[0]), ("finish", finish, route.points[-1]),
    ):
        features.append(feature("Point", point.geojson(), kind=kind, label=location.label))

    stops = []
    all_legs_m = []
    fuel_m = CAPACITY_M
    last_route_position_m = 0.0
    detours_m = 0.0
    spend = Decimal(0)
    purchased_gallons = 0.0
    for sequence, purchase in enumerate(purchases, start=1):
        stop = purchase.stop
        station = stop.station
        leg_m = stop.milepost_m - last_route_position_m + stop.access_m
        fuel_m -= leg_m
        fuel_on_arrival = max(0.0, fuel_m) / METERS_PER_GALLON
        fuel_m += purchase.fuel_m
        leg_cost = fuel_charge(purchase.gallons, station.price)
        spend += leg_cost
        purchased_gallons += purchase.gallons
        detours_m += 2 * stop.access_m
        all_legs_m.append(leg_m)
        last_route_position_m = stop.milepost_m - stop.access_m
        attributes = {
            "sequence": sequence, "station_id": station.id, "name": station.name,
            "address": station.address, "city": station.city, "state": station.state,
            "location_source": station.location_source, "coordinates": station.point.geojson(),
            "route_mile": miles(stop.milepost_m), "leg_miles": miles(leg_m),
            "estimated_round_trip_detour_miles": miles(2 * stop.access_m),
            "price_per_gallon_usd": station.price,
            "gallons_purchased": round(purchase.gallons, 4), "cost_usd": usd(leg_cost),
            "arrival_fuel_gallons": round(fuel_on_arrival, 4),
            "departure_fuel_gallons": round(fuel_m / METERS_PER_GALLON, 4),
        }
        stops.append(attributes)
        features.append(feature("Point", station.point.geojson(), kind="fuel", **attributes))
        if stop.access_m:
            features.append(feature(
                "LineString", [stop.route_point.geojson(), station.point.geojson()],
                kind="estimated_access", sequence=sequence,
            ))

    final_leg_m = route.length_m - last_route_position_m
    all_legs_m.append(final_leg_m)
    total_m = route.length_m + detours_m
    price, price_source = starting_price(start.point, catalog)
    opening_gallons_used = min(total_m, CAPACITY_M) / METERS_PER_GALLON
    opening_cost = fuel_charge(opening_gallons_used, price)
    payload = {
        "start": endpoint_result(start, route.points[0]),
        "finish": endpoint_result(finish, route.points[-1]),
        "trip": {
            "route_miles": miles(route.length_m),
            "estimated_detour_miles": miles(detours_m),
            "estimated_driving_miles": miles(total_m),
            "route_duration_minutes": round(route.duration_s / 60, 2),
            "max_leg_miles": miles(max(all_legs_m)),
            "final_leg_miles": miles(final_leg_m),
            "stop_count": len(stops),
        },
        "fuel": {
            "range_miles": RANGE_MILES, "miles_per_gallon": MILES_PER_GALLON,
            "starting_fuel_gallons": CAPACITY_M / METERS_PER_GALLON,
            "gallons_consumed": round(total_m / METERS_PER_GALLON, 4),
            "gallons_purchased_en_route": round(purchased_gallons, 4),
            "gallons_remaining": round(max(0.0, fuel_m - final_leg_m) / METERS_PER_GALLON, 4),
            "opening_fuel_gallons_consumed": round(opening_gallons_used, 4),
            "opening_fuel_price_per_gallon_usd": price,
            "opening_fuel_price_source": price_source,
            "estimated_opening_fuel_cost_usd": usd(opening_cost),
            "en_route_fuel_spend_usd": usd(spend),
            "estimated_total_fuel_cost_usd": usd(opening_cost + spend),
        },
        "fuel_stops": stops,
        "map": {"type": "FeatureCollection", "features": features},
        "data": {
            "prices": catalog.dataset, "station_coverage": catalog.coverage, "location_tier": coverage,
            "routing": "OSRM / OpenStreetMap", "access_distance_multiplier": ACCESS_MULTIPLIER,
        },
    }
    return TripPlan(payload, catalog.revision, route.expires_at)
