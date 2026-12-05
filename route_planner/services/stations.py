"""Find the fuel stations along a route, and where along the route each one is.

All 6,626 stations are loaded from the database ONCE into numpy arrays. For each request:
  1. the route line is resampled to a point every 0.5 mile (so long straight road
     segments have no gaps),
  2. a KD-tree is built over those route points (3-D unit-sphere coordinates, so
     distances are true Earth distances, not distorted lat/lon degrees),
  3. every station is matched to its nearest route point in one vectorised query.
A station counts as "on the route" if it is within FUEL_PLAN["MAX_OFF_ROUTE_MILES"] of the road.
Its position along the trip ("mile marker") is the route distance at that nearest point.
Typical cost: a few milliseconds for a coast-to-coast trip.
"""

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from scipy.spatial import cKDTree

from route_planner.models import FuelStation
from route_planner.services.geo import EARTH_RADIUS_MILES, haversine_miles_np

RESAMPLE_STEP_MILES = 0.5


@dataclass(frozen=True)
class StationIndex:
    ids: np.ndarray        # opis_id
    lats: np.ndarray
    lons: np.ndarray
    prices: np.ndarray     # float USD/gallon (used for optimisation only; money is re-computed in Decimal)
    xyz: np.ndarray        # unit-sphere coordinates, shape (N, 3)
    rows: dict             # opis_id -> dict with display fields


@dataclass(frozen=True)
class RouteStation:
    opis_id: int
    mile: float            # distance from the start along the route
    off_route_miles: float  # straight-line distance from the road (approximate - see README)
    price: float


def to_unit_xyz(lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    lat, lon = np.radians(lats), np.radians(lons)
    return np.column_stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)))


@lru_cache(maxsize=1)
def station_index() -> StationIndex:
    fields = ("opis_id", "name", "address", "city", "state", "price", "latitude", "longitude")
    rows = list(FuelStation.objects.values(*fields))
    if not rows:
        raise RuntimeError("No fuel stations loaded. Run: python manage.py import_stations")
    lats = np.array([r["latitude"] for r in rows])
    lons = np.array([r["longitude"] for r in rows])
    return StationIndex(
        ids=np.array([r["opis_id"] for r in rows]),
        lats=lats,
        lons=lons,
        prices=np.array([float(r["price"]) for r in rows]),
        xyz=to_unit_xyz(lats, lons),
        rows={r["opis_id"]: r for r in rows},
    )


def resample_route(points: np.ndarray, step_miles: float = RESAMPLE_STEP_MILES) -> tuple[np.ndarray, np.ndarray]:
    """Points every `step_miles` along the route line, and the route distance at each one."""
    seg = haversine_miles_np(points[:-1, 0], points[:-1, 1], points[1:, 0], points[1:, 1])
    cum = np.concatenate(([0.0], np.cumsum(seg)))
    total = cum[-1]
    if total == 0:
        return points[:1].copy(), np.zeros(1)
    targets = np.append(np.arange(0.0, total, step_miles), total)
    lats = np.interp(targets, cum, points[:, 0])
    lons = np.interp(targets, cum, points[:, 1])
    return np.column_stack((lats, lons)), targets


def stations_along_route(points: np.ndarray, route_miles: float, max_off_route_miles: float) -> list[RouteStation]:
    """Stations within `max_off_route_miles` of the route, sorted by their position along it.

    `route_miles` is the routing provider's official distance; mile markers are scaled to it
    so that the last mile marker equals the trip length exactly.
    """
    index = station_index()
    sampled, cum = resample_route(points)
    scale = route_miles / cum[-1] if cum[-1] > 0 else 1.0

    tree = cKDTree(to_unit_xyz(sampled[:, 0], sampled[:, 1]))
    max_chord = 2 * np.sin(max_off_route_miles / (2 * EARTH_RADIUS_MILES))
    chord, nearest = tree.query(index.xyz, k=1, distance_upper_bound=max_chord)
    hit = np.isfinite(chord)

    off_route = 2 * EARTH_RADIUS_MILES * np.arcsin(np.clip(chord[hit] / 2, 0, 1))
    miles = cum[nearest[hit]] * scale
    found = [
        RouteStation(int(i), float(m), float(d), float(p))
        for i, m, d, p in zip(index.ids[hit], miles, off_route, index.prices[hit])
    ]
    found.sort(key=lambda s: (s.mile, s.price))
    return found
