"""End-to-end API tests: real station data, a recorded real route (no network)."""

import io
import json
from pathlib import Path
from unittest import mock

import numpy as np
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase

from route_planner.exceptions import RoutingServiceError
from route_planner.models import FuelStation
from route_planner.services.routing import Route
from route_planner.services.stations import station_index

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "route_chicago_dallas.json").read_text())
URL = "/api/route/"


def recorded_route(*_args, **_kwargs):
    points = np.array([[lat, lon] for lon, lat in FIXTURE["coordinates_lon_lat"]])
    return Route(FIXTURE["distance_miles"], FIXTURE["duration_hours"], points, "osrm")


class RouteApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("import_stations", stdout=io.StringIO())

    def setUp(self):
        cache.clear()
        station_index.cache_clear()
        self.addCleanup(station_index.cache_clear)
        patcher = mock.patch("route_planner.services.planner.get_route", side_effect=recorded_route)
        self.get_route = patcher.start()
        self.addCleanup(patcher.stop)

    def test_get_returns_a_consistent_plan(self):
        resp = self.client.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        s = data["summary"]

        # money: stop costs + first-leg fuel add up to the total, to the cent
        parts = [stop["cost"] for stop in data["fuel_stops"]] + [data["starting_fuel"]["cost"]]
        self.assertAlmostEqual(sum(parts), s["total_fuel_cost"], places=2)
        # every stop: cost = gallons x price (rounded to cents)
        for stop in data["fuel_stops"]:
            self.assertAlmostEqual(stop["gallons_purchased"] * stop["price_per_gallon"], stop["cost"], delta=0.006)
        # fuel: everything bought = everything burned (miles / 10 mpg)
        bought = sum(stop["gallons_purchased"] for stop in data["fuel_stops"]) + data["starting_fuel"]["gallons"]
        self.assertAlmostEqual(bought, s["distance_miles"] / 10, delta=0.01)
        # range: never more than 500 miles without fuel
        legs = [stop["miles_since_previous_stop"] for stop in data["fuel_stops"]] + [s["last_leg_miles"]]
        self.assertTrue(all(leg <= 500 for leg in legs), legs)
        self.assertAlmostEqual(sum(legs), s["distance_miles"], delta=0.3)
        # map + routing call budget
        self.assertEqual(data["route"]["geometry"]["type"], "LineString")
        self.assertIn("/api/route/map/?", data["map_url"])
        self.assertEqual(data["meta"]["routing_api_calls"], 1)
        self.assertEqual(self.get_route.call_count, 1)
        self.assertNotIn("_candidates", data)

    def test_post_gives_the_same_plan(self):
        get = self.client.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"}).json()
        post = self.client.post(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"}, content_type="application/json").json()
        self.assertEqual(get["summary"], post["summary"])
        self.assertEqual(get["fuel_stops"], post["fuel_stops"])

    def test_stop_penalty_zero_is_cheapest(self):
        default = self.client.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"}).json()["summary"]
        cheapest = self.client.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX", "stop_penalty": 0}).json()["summary"]
        self.assertLessEqual(cheapest["total_fuel_cost"], default["total_fuel_cost"])
        self.assertGreaterEqual(cheapest["number_of_stops"], default["number_of_stops"])

    def test_full_tank_at_start_costs_less_and_is_not_charged(self):
        data = self.client.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX", "start_fuel_gallons": 50}).json()
        self.assertEqual(data["starting_fuel"]["mode"], "provided")
        self.assertEqual(data["starting_fuel"]["cost"], 0.0)
        bought = sum(stop["gallons_purchased"] for stop in data["fuel_stops"])
        self.assertAlmostEqual(bought, data["summary"]["distance_miles"] / 10 - 50, delta=0.01)

    def test_validation_errors(self):
        cases = [
            ({"start": "Chicago, IL"}, "validation_error"),
            ({"start": "Chicago, IL", "finish": "Dallas, TX", "start_fuel_gallons": 80}, "validation_error"),
            ({"start": "Chicago, IL", "finish": "Dallas, TX", "stop_penalty": "nan"}, "validation_error"),
            ({"start": "Toronto, ON", "finish": "Dallas, TX"}, "invalid_location"),
            ({"start": "Dallas, TX", "finish": "Dallas, Texas"}, "invalid_location"),
        ]
        for params, code in cases:
            resp = self.client.get(URL, params)
            self.assertEqual(resp.status_code, 400, params)
            self.assertEqual(resp.json()["error"]["code"], code, params)
        self.get_route.assert_not_called()   # bad input never reaches the routing API

    def test_bad_json_and_wrong_method(self):
        resp = self.client.post(URL, "{bad", content_type="application/json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.client.post(URL, [1, 2], content_type="application/json").status_code, 400)
        self.assertEqual(self.client.put(URL).status_code, 405)

    def test_routing_failure_is_a_clean_502(self):
        self.get_route.side_effect = RoutingServiceError("The routing service timed out. Please try again.")
        resp = self.client.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"})
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["error"]["code"], "routing_service_error")

    def test_no_station_data_is_a_clean_503(self):
        FuelStation.objects.all().delete()
        station_index.cache_clear()
        resp = self.client.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"})
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["error"]["code"], "station_data_missing")

    def test_map_page(self):
        empty = self.client.get("/api/route/map/")
        self.assertEqual(empty.status_code, 200)
        page = self.client.get("/api/route/map/", {"start": "Chicago, IL", "finish": "Dallas, TX"})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'id="plan-data"')
        self.assertContains(page, "leaflet@1.9.4")
        bad = self.client.get("/api/route/map/", {"start": "Toronto, ON", "finish": "Dallas, TX"})
        self.assertEqual(bad.status_code, 400)
        self.assertContains(bad, "not a US state", status_code=400)

    def test_home_page_opens_the_map(self):
        resp = self.client.get("/")
        self.assertRedirects(resp, "/api/route/map/")

    def test_health(self):
        self.assertEqual(self.client.get("/api/health/").json(), {"status": "ok"})
