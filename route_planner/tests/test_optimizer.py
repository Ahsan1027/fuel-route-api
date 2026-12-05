"""Fuel-plan tests with small examples that can be checked by hand.

Truck: 500-mile range, 10 mpg -> 50-gallon tank.
"""

import itertools

import numpy as np
from django.test import SimpleTestCase, TestCase

from route_planner.exceptions import NoFuelPlanError
from route_planner.models import FuelStation
from route_planner.services.optimizer import plan_fuel_stops
from route_planner.services.stations import RouteStation, station_index, stations_along_route


def st(opis_id, mile, price):
    return RouteStation(opis_id=opis_id, mile=mile, off_route_miles=0.0, price=price)


def plan(stations, trip, start=None, penalty=0.0):
    return plan_fuel_stops(stations, trip, 500, 10, start, penalty)


def total_cost(p):
    cost = sum(x.gallons * x.station.price for x in p.purchases)
    if p.start_fuel_charged_at:
        cost += p.start_fuel_gallons * p.start_fuel_charged_at.price
    return cost


def bought(p):
    return [(x.station.opis_id, round(x.gallons, 6)) for x in p.purchases]


class HandCheckedPlans(SimpleTestCase):
    def test_buy_just_enough_then_fill_up_where_cheapest(self):
        # A(mile 0, $3) -> B(400, $2) -> C(600, $4) -> destination at mile 1000.
        # A: B is cheaper -> buy just enough to reach B: 40 gal ($120)
        # B: nothing cheaper in reach and destination 600 mi away -> fill 50 gal ($100)
        # C: arrive with 30 gal, need 40 -> buy 10 gal ($40).  Total $260 for 100 gal.
        p = plan([st(1, 0, 3.0), st(2, 400, 2.0), st(3, 600, 4.0)], 1000)
        self.assertEqual(bought(p), [(1, 40.0), (2, 50.0), (3, 10.0)])
        self.assertAlmostEqual(total_cost(p), 260.0)

    def test_total_gallons_always_equal_trip_over_mpg(self):
        p = plan([st(1, 3, 3.0), st(2, 250, 2.5), st(3, 480, 3.5), st(4, 700, 2.9)], 1100)
        gallons = p.start_fuel_gallons + sum(x.gallons for x in p.purchases)
        self.assertAlmostEqual(gallons, 110.0)

    def test_first_stop_can_be_any_station_in_the_first_25_miles(self):
        # A(0, $3.10) and B(5, $3.00). Better: drive the 5 miles and fill at B only.
        # 30 gal x $3.00 = $90.00 (instead of a silly 0.5-gal stop at A).
        p = plan([st(1, 0, 3.10), st(2, 5, 3.00)], 300)
        self.assertEqual(bought(p), [(2, 29.5)])
        self.assertEqual(p.start_fuel_charged_at.opis_id, 2)
        self.assertAlmostEqual(total_cost(p), 90.0)

    def test_stop_penalty_removes_stops_that_save_almost_nothing(self):
        # A(0, $3.00), B(100, $2.99), trip 400 mi.
        # No penalty: 10 gal at A + 30 gal at B = $119.70 (2 stops).
        # $5 penalty: 1 stop is better (40 gal at A = $120.00 + $5 < $119.70 + $10).
        stations = [st(1, 0, 3.00), st(2, 100, 2.99)]
        self.assertEqual(len(plan(stations, 400).purchases), 2)
        self.assertAlmostEqual(total_cost(plan(stations, 400)), 119.70)
        one_stop = plan(stations, 400, penalty=5)
        self.assertEqual(bought(one_stop), [(1, 40.0)])
        self.assertAlmostEqual(total_cost(one_stop), 120.0)

    def test_never_more_than_500_miles_between_fuel(self):
        stations = [st(i, m, 3 + (i % 3) * 0.2) for i, m in enumerate(range(0, 2400, 90))]
        p = plan(stations, 2400, penalty=5)
        miles = [0.0] + [x.station.mile for x in p.purchases] + [2400.0]
        for x in p.purchases:  # tank never above 50 gal, legs always coverable
            self.assertLessEqual(x.fuel_on_departure, 50 + 1e-9)
        self.assertTrue(all(b - a <= 500 + 1e-9 for a, b in itertools.pairwise(miles)))

    def test_starting_fuel_is_used_first(self):
        self.assertEqual(plan([st(1, 100, 3.0)], 400, start=50).purchases, [])   # full tank, 400 mi
        p = plan([st(1, 450, 3.0)], 800, start=50)                               # need 30 more gal
        self.assertEqual(bought(p), [(1, 30.0)])

    def test_impossible_gap_is_explained(self):
        with self.assertRaisesMessage(NoFuelPlanError, "between mile 0 and mile 600"):
            plan([st(1, 0, 3.0), st(2, 600, 3.0)], 700)

    def test_first_station_beyond_range(self):
        with self.assertRaisesMessage(NoFuelPlanError, "beyond the vehicle's 500-mile range"):
            plan([st(1, 538, 3.0)], 900)

    def test_no_stations(self):
        with self.assertRaises(NoFuelPlanError):
            plan([], 300)


class StationsAlongRouteTests(TestCase):
    """A straight east-west test road along latitude 40 N, ~265 miles long."""

    @classmethod
    def setUpTestData(cls):
        def add(opis_id, lat, lon, price):
            FuelStation.objects.create(opis_id=opis_id, name=f"S{opis_id}", address="", city="X", state="KS",
                                       price=price, latitude=lat, longitude=lon, location_source="census")
        add(1, 40.0, -100.0, "3.000")     # on the road, at the start
        add(2, 40.03, -98.0, "2.900")     # ~2 miles off the road, ~106 miles in
        add(3, 40.15, -97.0, "2.500")     # ~10 miles off the road -> excluded at 5 mi
        add(4, 40.0, -101.0, "2.000")     # behind the start -> not on the route
        add(5, 40.0, -95.0, "3.100")      # at the finish

    def setUp(self):
        station_index.cache_clear()
        self.addCleanup(station_index.cache_clear)
        self.road = np.array([[40.0, -100.0], [40.0, -95.0]])   # only two points: tests resampling

    def test_finds_nearby_stations_in_route_order(self):
        found = stations_along_route(self.road, 265.0, max_off_route_miles=5)
        self.assertEqual([s.opis_id for s in found], [1, 2, 5])
        self.assertAlmostEqual(found[0].mile, 0.0, delta=0.5)
        self.assertAlmostEqual(found[1].mile, 106.0, delta=2)
        self.assertAlmostEqual(found[1].off_route_miles, 2.07, delta=0.3)
        self.assertAlmostEqual(found[2].mile, 265.0, delta=0.5)

    def test_wider_corridor_includes_more(self):
        ids = [s.opis_id for s in stations_along_route(self.road, 265.0, max_off_route_miles=12)]
        self.assertIn(3, ids)
        self.assertNotIn(4, ids)
