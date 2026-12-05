"""Offline lookup of US place coordinates (data/us_places.csv, built from the US Census).

Loaded once per process and kept in memory (~56k places, a few MB), so lookups are
instant and cost zero external API calls.

Ranks (lower is better):
  0 incorporated city/town/village   1 CDP (named unincorporated community)
  2 township / New England town       3 statistical area only (CCD, UT, precinct...) - weak
"""

import csv
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from django.conf import settings

from route_planner.geo_names import census_name_variants, display_name, normalize_place_name
from route_planner.services.geo import haversine_miles, haversine_miles_np

WEAK_RANK = 3
# Two best-ranked places with the same name further apart than this = we cannot tell which one.
AMBIGUOUS_MILES = 15


@dataclass(frozen=True)
class Place:
    name: str
    state: str
    lat: float
    lon: float
    rank: int = 0
    ambiguous: bool = False  # several equally good places share this name in the state

    @property
    def weak(self) -> bool:
        return self.rank >= WEAK_RANK


@lru_cache(maxsize=1)
def _index() -> dict[tuple[str, str], Place]:
    candidates: dict[tuple[str, str], list[tuple[tuple, Place]]] = {}
    path = settings.BASE_DIR / "data" / "us_places.csv"
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rank = int(row["rank"])
            place = Place(display_name(row["name"]), row["state"], float(row["lat"]), float(row["lon"]), rank)
            for variant, strength in census_name_variants(row["name"]):
                # 1) real towns beat townships/statistical areas, 2) exact names beat aliases,
                # 3) incorporated cities beat CDPs.
                priority = (rank >= 2, strength, rank)
                candidates.setdefault((normalize_place_name(variant), row["state"]), []).append((priority, place))

    index = {}
    for key, options in candidates.items():
        top = min(priority for priority, _ in options)
        best = [place for priority, place in options if priority == top]
        chosen = best[0]
        ambiguous = any(haversine_miles(chosen.lat, chosen.lon, p.lat, p.lon) > AMBIGUOUS_MILES for p in best[1:])
        index[key] = Place(chosen.name, chosen.state, chosen.lat, chosen.lon, chosen.rank, ambiguous)
    return index


def find_place(city: str, state: str) -> Place | None:
    """Coordinates for a city/town in a state (2-letter code), or None if unknown."""
    return _index().get((normalize_place_name(city), state.strip().upper()))


def find_place_any_state(city: str) -> list[Place]:
    """Every state's best match for a city name (used when the caller gave no state)."""
    key = normalize_place_name(city)
    return [place for (name, _state), place in _index().items() if name == key and not place.weak]


@lru_cache(maxsize=1)
def _town_points() -> tuple[np.ndarray, np.ndarray, list[Place]]:
    towns = list({(p.name, p.state, p.lat, p.lon): p for p in _index().values() if not p.weak}.values())
    return np.array([p.lat for p in towns]), np.array([p.lon for p in towns]), towns


def nearest_place(lat: float, lon: float) -> tuple[Place, float]:
    """The closest US town to a point, and its distance in miles."""
    lats, lons, towns = _town_points()
    distances = haversine_miles_np(lat, lon, lats, lons)
    i = int(np.argmin(distances))
    return towns[i], float(distances[i])
