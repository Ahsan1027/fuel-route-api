"""Cheapest fuel plan along a fixed route ("gas station problem").

Model
-----
* The tank holds `max_range_miles` of fuel (500 miles = 50 gallons at 10 mpg).
* Each station sells at its own fixed price; any amount can be bought.
* The truck must never run dry and never buys more fuel than the trip needs.
* Objective: total fuel cost  +  `stop_penalty` dollars for every stop.
  The penalty is NOT money spent - it only stops the plan from making silly stops
  (e.g. pulling in to buy 0.3 gallons to save 4 cents). stop_penalty=0 gives the
  mathematically cheapest plan.

Algorithm - dynamic programming over stops (Khuller, Malekian & Mestre,
"To fill or not to fill: the gas station problem", ACM TALG 2011):
  Lemma: for a given sequence of stops, an optimal purchase plan buys at each stop either
    * just enough fuel to reach the next stop   (when the next stop is cheaper), or
    * a full tank                               (when the next stop is not cheaper).
  So when the truck arrives at stop j its fuel is either 0, or R - dist(i, j) after filling
  up at an earlier stop i (or whatever is left of the starting fuel). That gives a small,
  exact state space: (stop j, which of those arrival levels). We solve it backwards from
  the destination with numpy, then walk forwards to read out the plan.
  Typical run time: a few milliseconds.

Starting fuel
-------------
* start_fuel_gallons=None ("start empty", default): the truck must fuel up at a station
  within the first `first_stop_within_miles` of the route (or at the first station, if none is
  that close). The optimizer picks WHICH one. The few miles driven to get there are charged at
  that station's price, so the reported total covers ALL fuel the trip burns (miles / mpg).
* start_fuel_gallons=X: the truck starts with X gallons already paid for.
"""

import itertools
from dataclasses import dataclass, field

import numpy as np

from route_planner.exceptions import NoFuelPlanError
from route_planner.services.stations import RouteStation

EPS = 1e-9
INF = float("inf")


@dataclass
class Purchase:
    station: RouteStation
    gallons: float
    fuel_on_arrival: float     # gallons in the tank when pulling in
    fuel_on_departure: float   # gallons in the tank when leaving


@dataclass
class FuelPlan:
    purchases: list[Purchase]
    start_fuel_gallons: float                          # gallons in the tank at the start
    start_fuel_charged_at: RouteStation | None = None  # "start empty" mode: first leg priced here
    warnings: list[str] = field(default_factory=list)


def plan_fuel_stops(
    stations: list[RouteStation],
    trip_miles: float,
    max_range_miles: float,
    mpg: float,
    start_fuel_gallons: float | None = None,
    stop_penalty: float = 0.0,
    first_stop_within_miles: float = 25.0,
) -> FuelPlan:
    R, D = max_range_miles, trip_miles
    capacity = R / mpg
    if start_fuel_gallons is not None and not 0 <= start_fuel_gallons <= capacity + EPS:
        raise ValueError(f"start_fuel_gallons must be between 0 and {capacity:g}")

    stations = sorted(stations, key=lambda s: (s.mile, s.price))
    start_empty = start_fuel_gallons is None
    if start_empty:
        if not stations:
            raise NoFuelPlanError(f"No fuel stations were found along this {D:.0f}-mile route.")
        if stations[0].mile > R + EPS:
            raise NoFuelPlanError(
                f"The first fuel station on this route is at mile {stations[0].mile:.0f}, "
                f"beyond the vehicle's {R:.0f}-mile range."
            )
        # The first stop may be any station up to this mile (at least the first station).
        start_miles = min(R, max(first_stop_within_miles, stations[0].mile))
    else:
        start_miles = start_fuel_gallons * mpg
        if D <= start_miles + EPS:               # enough fuel on board for the whole trip
            return FuelPlan([], start_fuel_gallons)

    _check_gaps(stations, D, R, start_miles)

    x = np.array([s.mile for s in stations], dtype=float)
    c = np.array([s.price for s in stations], dtype=float) / mpg   # $ per mile of fuel
    n = len(stations)
    lam = float(stop_penalty)

    # Value tables: best (cost + penalties) from arriving at stop j until the destination.
    V0 = np.full(n, INF)                  # arriving at j with an empty tank
    VF = np.full((n, n), INF)             # VF[j, i]: arriving at j after filling up at stop i
    VS = np.full(n, INF)                  # arriving at j straight from the start
    choice0, choiceF, choiceS = {}, {}, {}

    for j in range(n - 1, -1, -1):
        # --- the possible fuel levels on arrival at j --------------------------------
        fill_from = [i for i in range(j) if 0 <= x[j] - x[i] <= R and c[i] <= c[j]]
        levels = [0.0] + [R - (x[j] - x[i]) for i in fill_from]
        from_start = not start_empty and x[j] <= start_miles + EPS
        if from_start:
            levels.append(start_miles - x[j])
        g = np.array(levels)[:, None]                      # column: one row per arrival level

        best = np.full(len(levels), INF)
        best_choice = [None] * len(levels)

        # --- option A: drive to the destination -----------------------------------------
        d_dest = D - x[j]
        if d_dest <= R + EPS:
            buy = d_dest - g[:, 0]
            val = np.where(buy > EPS, lam + np.maximum(buy, 0) * c[j], 0.0)
            for r, v in enumerate(val):
                best[r], best_choice[r] = v, ("dest", None)

        # --- option B: drive to a later stop k -------------------------------------------
        ks = np.arange(j + 1, n)
        ks = ks[(x[ks] - x[j]) <= R + EPS]
        if ks.size:
            d = (x[ks] - x[j])[None, :]                    # row: one column per next stop
            cheaper = (c[ks] < c[j])[None, :]
            buy_just_enough = d - g                        # next stop cheaper -> just enough
            buy_fill = np.broadcast_to(R - g, buy_just_enough.shape)   # else -> fill up
            buy = np.where(cheaper, buy_just_enough, buy_fill)
            future = np.where(cheaper, V0[ks][None, :], VF[ks, j][None, :])
            total = lam + buy * c[j] + future
            total = np.where(buy > EPS, total, INF)        # a stop that buys nothing is pointless
            k_best = np.argmin(total, axis=1)
            v_best = total[np.arange(len(levels)), k_best]
            for r in range(len(levels)):
                if v_best[r] < best[r] - 1e-12:
                    best[r] = v_best[r]
                    best_choice[r] = ("fill" if not cheaper[0, k_best[r]] else "just", int(ks[k_best[r]]))

        V0[j], choice0[j] = best[0], best_choice[0]
        for r, i in enumerate(fill_from, start=1):
            VF[j, i], choiceF[(j, i)] = best[r], best_choice[r]
        if from_start:
            VS[j], choiceS[j] = best[-1], best_choice[-1]

    first_options = [j for j in range(n) if x[j] <= start_miles + EPS]
    if start_empty:
        # Arrive at the first stop empty; the fuel used to get there is charged at its price.
        start_cost = {j: x[j] * c[j] + V0[j] for j in first_options}
    else:
        start_cost = {j: VS[j] for j in first_options}
    if not first_options or min(start_cost.values()) == INF:
        raise NoFuelPlanError("No fuel plan can complete this route within the vehicle's range.")
    j = min(first_options, key=lambda k: (start_cost[k], x[k]))

    # --- walk forwards to read the plan ------------------------------------------------
    if start_empty:
        plan = FuelPlan([], x[j] / mpg, stations[j])
        fuel, decision = 0.0, choice0[j]
    else:
        plan = FuelPlan([], start_miles / mpg)
        fuel, decision = start_miles - x[j], choiceS[j]   # miles of fuel on arrival
    while True:
        kind, k = decision
        if kind == "dest":
            buy = max(0.0, (D - x[j]) - fuel)
        elif kind == "just":
            buy = (x[k] - x[j]) - fuel
        else:
            buy = R - fuel
        if buy > EPS:
            plan.purchases.append(Purchase(stations[j], buy / mpg, fuel / mpg, (fuel + buy) / mpg))
        if kind == "dest":
            return plan
        fuel = fuel + buy - (x[k] - x[j])
        decision = choice0[k] if kind == "just" else choiceF[(k, j)]
        j = k


def _check_gaps(stations: list[RouteStation], D: float, R: float, start_miles: float) -> None:
    """Explain clearly where the trip is impossible (a stretch longer than the range)."""
    if not stations or stations[0].mile > start_miles + EPS:
        first = stations[0].mile if stations else D
        raise NoFuelPlanError(
            f"Not enough fuel to reach the first fuel station (mile {first:.0f})."
        )
    points = [s.mile for s in stations] + [D]
    for a, b in itertools.pairwise(points):
        if b - a > R + EPS:
            raise NoFuelPlanError(
                f"No fuel station between mile {a:.0f} and mile {b:.0f} of this route - "
                f"a {b - a:.0f}-mile gap, longer than the vehicle's {R:.0f}-mile range."
            )
