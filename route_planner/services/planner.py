"""Plan a trip: resolve start/finish -> route (1 API call) -> stations on route -> cheapest stops.

This is the only place the steps are wired together; the view only handles HTTP.
"""

import time
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from rest_framework.exceptions import APIException

from route_planner.exceptions import LocationError
from route_planner.services.geo import haversine_miles, simplify_line
from route_planner.services.locations import resolve_location
from route_planner.services.optimizer import plan_fuel_stops
from route_planner.services.routing import get_route
from route_planner.services.stations import station_index, stations_along_route

CENT = Decimal("0.01")
MILLI = Decimal("0.001")


class StationDataMissing(APIException):
    status_code = 503
    default_code = "station_data_missing"
    default_detail = "Fuel station data is not loaded. Run: python manage.py import_stations"


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def gallons(value: float) -> Decimal:
    return Decimal(str(value)).quantize(MILLI, rounding=ROUND_HALF_UP)


def plan_trip(start, finish, *, start_fuel_gallons=None, stop_penalty=None, max_off_route_miles=None) -> dict:
    t0 = time.perf_counter()
    vehicle, fuel_cfg = settings.VEHICLE, settings.FUEL_PLAN
    max_range, mpg = vehicle["MAX_RANGE_MILES"], vehicle["MILES_PER_GALLON"]
    stop_penalty = fuel_cfg["STOP_PENALTY_USD"] if stop_penalty is None else stop_penalty
    max_off_route = fuel_cfg["MAX_OFF_ROUTE_MILES"] if max_off_route_miles is None else max_off_route_miles

    try:
        index = station_index()
    except RuntimeError:
        raise StationDataMissing()

    # 1) start / finish -> coordinates (offline for "City, ST" and lat,lon)
    origin = resolve_location(start, "start")
    destination = resolve_location(finish, "finish")
    if haversine_miles(origin.lat, origin.lon, destination.lat, destination.lon) < 0.1:
        raise LocationError("'start' and 'finish' are the same place.")

    # 2) the ONE routing call (cached for repeated trips)
    route = get_route(origin.lat, origin.lon, destination.lat, destination.lon)

    # 3) stations along the route, 4) cheapest plan
    on_route = stations_along_route(route.points, route.distance_miles, max_off_route)
    plan = plan_fuel_stops(on_route, route.distance_miles, max_range, mpg,
                           start_fuel_gallons, stop_penalty, fuel_cfg["FIRST_STOP_WITHIN_MILES"])

    # 5) build the response (money in Decimal, rounded to cents per purchase like a receipt)
    stops, previous_mile, total_cost, total_gallons = [], 0.0, Decimal(0), Decimal(0)
    starting = None
    if plan.start_fuel_charged_at is not None:
        first = plan.start_fuel_charged_at
        price = Decimal(index.rows[first.opis_id]["price"])
        g = gallons(plan.start_fuel_gallons)
        cost = money(g * price)
        total_cost += cost
        total_gallons += g
        starting = {
            "mode": "empty",
            "description": "Truck starts empty and drives to its first fuel stop; that fuel is "
                           "charged at the first stop's price so the total covers the whole trip.",
            "miles_to_first_stop": round(first.mile, 1),
            "gallons": float(g),
            "cost": float(cost),
        }
    else:
        starting = {"mode": "provided", "gallons": round(plan.start_fuel_gallons, 3), "cost": 0.0,
                    "description": "Fuel already in the tank at the start is not charged."}

    for number, purchase in enumerate(plan.purchases, start=1):
        row = index.rows[purchase.station.opis_id]
        price = Decimal(row["price"])
        g = gallons(purchase.gallons)
        cost = money(g * price)
        total_cost += cost
        total_gallons += g
        stops.append({
            "stop": number,
            "opis_id": row["opis_id"],
            "name": row["name"],
            "address": row["address"],
            "city": row["city"],
            "state": row["state"],
            "lat": round(row["latitude"], 5),
            "lon": round(row["longitude"], 5),
            "price_per_gallon": float(price),          # exact price from the CSV
            "route_mile": round(purchase.station.mile, 1),
            "miles_since_previous_stop": round(purchase.station.mile - previous_mile, 1),
            "distance_from_route_miles": round(purchase.station.off_route_miles, 1),
            "fuel_on_arrival_gallons": round(purchase.fuel_on_arrival, 2),
            "gallons_purchased": float(g),
            "fuel_on_departure_gallons": round(purchase.fuel_on_departure, 2),
            "cost": float(cost),
        })
        previous_mile = purchase.station.mile

    simplified = simplify_line(route.points)
    fuel_used = route.distance_miles / mpg
    avg_price = (total_cost / total_gallons) if total_gallons else Decimal(0)

    return {
        "start": origin.as_dict(),
        "finish": destination.as_dict(),
        "summary": {
            "total_fuel_cost": float(money(total_cost)),
            "currency": "USD",
            "total_gallons": float(total_gallons),
            "fuel_used_gallons": round(fuel_used, 3),
            "number_of_stops": len(stops),
            "average_price_per_gallon": float(avg_price.quantize(MILLI, rounding=ROUND_HALF_UP)),
            "distance_miles": round(route.distance_miles, 1),
            "drive_time_hours": round(route.duration_hours, 1),
            "last_leg_miles": round(route.distance_miles - previous_mile, 1),
        },
        "starting_fuel": starting,
        "fuel_stops": stops,
        "route": {
            "provider": route.provider,
            "geometry": {"type": "LineString",
                         "coordinates": [[round(lon, 5), round(lat, 5)] for lat, lon in simplified]},
        },
        "vehicle": {"max_range_miles": max_range, "miles_per_gallon": mpg,
                    "tank_gallons": round(max_range / mpg, 3)},
        "settings_used": {"stop_penalty_usd": stop_penalty, "max_off_route_miles": max_off_route,
                          "first_stop_within_miles": fuel_cfg["FIRST_STOP_WITHIN_MILES"],
                          "start_fuel_gallons": start_fuel_gallons},
        "meta": {
            "external_api_calls": origin.external_api_calls + destination.external_api_calls
                                  + route.external_api_calls,
            "routing_api_calls": route.external_api_calls,
            "route_from_cache": route.from_cache,
            "stations_on_route": len(on_route),
            "route_points": len(route.points),
            "map_points": len(simplified),
            "processing_ms": round((time.perf_counter() - t0) * 1000, 1),
        },
        # For the map page: every station considered, so you can see why these were chosen.
        "_candidates": [
            {"lat": round(index.rows[s.opis_id]["latitude"], 5), "lon": round(index.rows[s.opis_id]["longitude"], 5),
             "price": round(s.price, 3), "name": index.rows[s.opis_id]["name"], "mile": round(s.mile, 1)}
            for s in on_route
        ],
    }
