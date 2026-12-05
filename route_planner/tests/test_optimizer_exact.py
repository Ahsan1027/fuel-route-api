"""Proof by comparison: the optimizer must equal an exact mixed-integer program (HiGHS).

For random trips we solve the same problem as a MILP:
    minimise  sum(price_k * gallons_k) + penalty * sum(stop_k)
    such that fuel on arrival >= 0 everywhere, fuel never exceeds the tank,
              gallons_k <= tank * stop_k,  stop_k in {0, 1}
and check that our dynamic-programming plan costs the same (to a fraction of a cent),
and that both agree on which trips are impossible.
"""

import random

import numpy as np
from django.test import SimpleTestCase
from scipy.optimize import Bounds, LinearConstraint, milp

from route_planner.exceptions import NoFuelPlanError
from route_planner.services.optimizer import plan_fuel_stops
from route_planner.services.stations import RouteStation

RANGE, MPG, WINDOW = 500.0, 10.0, 25.0


def milp_cost(stations, trip, start_gallons, penalty):
    n, cap = len(stations), RANGE / MPG
    x = np.array([s.mile for s in stations])
    p = np.array([s.price for s in stations])
    rows, lo, hi = [], [], []
    for k in range(n):
        r = np.zeros(2 * n); r[:k] = 1
        rows.append(r); lo.append(x[k] / MPG - start_gallons); hi.append(np.inf)            # arrive >= 0
        r = np.zeros(2 * n); r[:k + 1] = 1
        rows.append(r); lo.append(-np.inf); hi.append(cap - start_gallons + x[k] / MPG)      # <= tank
        r = np.zeros(2 * n); r[k] = 1; r[n + k] = -cap
        rows.append(r); lo.append(-np.inf); hi.append(0)                                     # buy only if stop
    r = np.zeros(2 * n); r[:n] = 1
    rows.append(r); lo.append(trip / MPG - start_gallons); hi.append(np.inf)                # reach the end
    res = milp(np.concatenate([p, np.full(n, penalty)]),
               constraints=LinearConstraint(np.array(rows), lo, hi),
               integrality=np.concatenate([np.zeros(n), np.ones(n)]),
               bounds=Bounds(0, np.concatenate([np.full(n, np.inf), np.ones(n)])),
               options={"mip_rel_gap": 1e-9, "disp": False})
    return res.fun if res.status == 0 else None


def exact_cost(stations, trip, start_gallons, penalty):
    if start_gallons is not None:
        return milp_cost(stations, trip, start_gallons, penalty)
    # "start empty": try every allowed first station; the drive there is charged at its price
    if stations[0].mile > RANGE:
        return None
    window, best = min(RANGE, max(WINDOW, stations[0].mile)), None
    for k, s in enumerate(stations):
        if s.mile > window:
            break
        rest = [RouteStation(t.opis_id, t.mile - s.mile, 0.0, t.price) for t in stations[k:]]
        v = milp_cost(rest, trip - s.mile, 0.0, penalty)
        if v is not None:
            v += s.mile / MPG * s.price
            best = v if best is None else min(best, v)
    return best


def our_cost(stations, trip, start_gallons, penalty):
    try:
        plan = plan_fuel_stops(stations, trip, RANGE, MPG, start_gallons, penalty, WINDOW)
    except NoFuelPlanError:
        return None
    cost = sum(x.gallons * x.station.price for x in plan.purchases) + penalty * len(plan.purchases)
    if plan.start_fuel_charged_at:
        cost += plan.start_fuel_gallons * plan.start_fuel_charged_at.price
    return cost


class OptimizerMatchesExactSolver(SimpleTestCase):
    def _run(self, seed, penalty, trips=120):
        rng = random.Random(seed)
        compared = 0
        for t in range(trips):
            trip = rng.uniform(30, 2500)
            stations = [RouteStation(k, rng.uniform(0, 40), 0.0, round(rng.uniform(2.7, 5.0), 3))
                        for k in range(rng.randint(0, 4))]
            stations += [RouteStation(100 + k, rng.uniform(0, trip), 0.0, round(rng.uniform(2.7, 5.0), 3))
                         for k in range(rng.randint(1, 30))]
            stations = sorted((s for s in stations if s.mile <= trip), key=lambda s: (s.mile, s.price))
            if not stations:
                continue
            start = rng.choice([None, None, 10.0, 25.0, 50.0])
            ours, exact = our_cost(stations, trip, start, penalty), exact_cost(stations, trip, start, penalty)
            self.assertEqual(ours is None, exact is None, f"trip {t}: feasibility differs ({ours} vs {exact})")
            if ours is not None:
                self.assertAlmostEqual(ours, exact, delta=1e-4, msg=f"trip {t}")
                compared += 1
        self.assertGreater(compared, trips // 3)

    def test_cheapest_plan_without_stop_penalty(self):
        self._run(seed=1, penalty=0.0)

    def test_with_default_stop_penalty(self):
        self._run(seed=2, penalty=5.0)
