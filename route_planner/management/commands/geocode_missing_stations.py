"""ONE-TIME data prep: coordinates for station towns the offline Census list cannot place well.

~97% of station towns are placed offline from data/us_places.csv (US Census). This
command handles the rest, ONCE, with OpenStreetMap Nominatim (free, max 1 request/sec):
  * missing    - small unincorporated places, e.g. "Ruther Glen, VA"
  * weak       - Census only knows a statistical county division (its centre can be
                 10+ miles from the town, e.g. Pecos, TX)
  * ambiguous  - two equally good towns with the same name in one state, e.g. two
                 "Liberty" boroughs in PA. These use a county-qualified query chosen by
                 hand from the station's address (its highway / interstate exit).

Answers are saved to data/station_geocode_overrides.csv (committed to the repo) and take
priority over the Census list on import. The API never calls Nominatim at request time.
Re-running only fetches towns that are not saved yet.
"""

import csv
import time
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand

from route_planner.data_prep import read_us_stations
from route_planner.geo_names import normalize_place_name
from route_planner.services.geo import haversine_miles
from route_planner.services.places import find_place

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "fuel-route-api-data-prep/1.0 (one-time offline geocoding)"
FIELDS = ["city", "state", "lat", "lon", "reason", "matched_name"]

# Hand-checked queries. Key = (town as written in the CSV, lower case; state).
# Comment = the station address that decided it.
ALIASES = {
    # Postal names that differ from the map name
    ("hot springs national park", "AR"): {"q": "Hot Springs, AR, USA"},
    ("pueblo of acoma", "NM"): {"q": "Acomita Lake, NM, USA"},               # I-40 exit 102 (Sky City)
    ("saint johns", "FL"): {"postalcode": "32259", "country": "USA"},       # I-95 exit 329
    ("etters", "PA"): {"q": "Goldsboro, York County, PA, USA"},             # I-83 exit 32
    # Same name twice in one state -> pick the county the station's road runs through
    ("fairfield", "NJ"): {"q": "Fairfield, Essex County, NJ, USA"},          # I-80 exit 47B
    ("taylor", "MO"): {"q": "Taylor, Marion County, MO, USA"},               # US-61 & US-24
    ("lewis", "NY"): {"q": "Lewis, Essex County, NY, USA"},                  # I-87 exit 32
    ("newburg", "PA"): {"q": "Newburg, Cumberland County, PA, USA"},         # I-76 (PA Tpk) exit 226
    ("casco", "MI"): {"q": "Casco Township, St. Clair County, MI, USA"},     # I-94 exit 257
    ("liberty", "PA"): {"q": "Liberty, Tioga County, PA, USA"},              # US-15 & SR-414
    ("monroe township", "NJ"): {"q": "Monroe Township, Middlesex County, NJ, USA"},  # NJ Tpk exit 8A
    ("wilmington", "IL"): {"q": "Wilmington, Will County, IL, USA"},         # I-55 exit 240
    ("prairie hill", "TX"): {"q": "Prairie Hill, Limestone County, TX, USA"},  # SR-84 & FM-73
}


def overrides_path() -> Path:
    return settings.BASE_DIR / "data" / "station_geocode_overrides.csv"


def load_overrides() -> dict[tuple[str, str], dict]:
    path = overrides_path()
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return {(r["city"].lower(), r["state"]): r for r in csv.DictReader(f)}


def needs_lookup(city: str, state: str) -> str | None:
    """Why this town needs a geocoder answer, or None if the Census list is good enough."""
    if (city.lower(), state) in ALIASES:
        return "alias"
    place = find_place(city, state)
    if place is None:
        return "missing"
    if place.ambiguous:
        return "ambiguous"
    if place.weak:
        return "weak"
    return None


class Command(BaseCommand):
    help = "Geocode (once) station towns that the offline Census list cannot place reliably."

    def handle(self, *args, **opts):
        stations, _ = read_us_stations(settings.BASE_DIR / "data" / "fuel-prices-for-be-assessment.csv")
        overrides = load_overrides()
        todo = sorted({
            (s.city, s.state, reason) for s in stations
            if (reason := needs_lookup(s.city, s.state)) and (s.city.lower(), s.state) not in overrides
        })
        self.stdout.write(f"{len(todo)} towns to look up ({len(overrides)} already saved).")

        session = requests.Session()
        session.headers["User-Agent"] = USER_AGENT
        failed = []
        for i, (city, state, reason) in enumerate(todo, 1):
            result = self._lookup(session, city, state)
            if result:
                overrides[(city.lower(), state)] = {**result, "reason": reason}
                self.stdout.write(f"[{i}/{len(todo)}] OK   ({reason}) {city}, {state} -> {result['lat']}, {result['lon']}")
            else:
                failed.append(f"{city}, {state}")
                self.stdout.write(self.style.WARNING(f"[{i}/{len(todo)}] MISS ({reason}) {city}, {state}"))
            time.sleep(1.1)  # Nominatim usage policy: max 1 request per second

        with overrides_path().open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            writer.writeheader()
            for key in sorted(overrides):
                writer.writerow({k: overrides[key].get(k, "") for k in FIELDS})
        self.stdout.write(self.style.SUCCESS(f"Saved {len(overrides)} overrides. Not found: {failed or 'none'}"))
        self._report_disagreements(overrides)

    def _report_disagreements(self, overrides):
        """Print towns where the saved answer and a good Census answer differ a lot (for review)."""
        for (city, state), o in sorted(overrides.items()):
            place = find_place(city, state)
            if place and not place.weak and not place.ambiguous:
                gap = haversine_miles(place.lat, place.lon, float(o["lat"]), float(o["lon"]))
                if gap > 10:
                    self.stdout.write(self.style.WARNING(
                        f"REVIEW {o['city']}, {state}: saved answer is {gap:.0f} mi from Census '{place.name}'"
                    ))

    def _lookup(self, session, city: str, state: str) -> dict | None:
        base = {"format": "json", "addressdetails": 1, "limit": 5, "countrycodes": "us"}
        alias = ALIASES.get((city.lower(), state))
        attempts = [alias] if alias else [
            {"city": city, "state": state, "country": "USA"},   # structured search
            {"q": f"{city}, {state}, USA"},                      # free-text fallback
        ]
        for i, query in enumerate(attempts):
            if i:
                time.sleep(1.1)
            result = self._request(session, {**base, **query}, city, state)
            if result:
                return result
        return None

    def _request(self, session, params: dict, city: str, state: str) -> dict | None:
        try:
            resp = session.get(NOMINATIM_URL, params=params, timeout=20)
            resp.raise_for_status()
            results = resp.json()
        except (requests.RequestException, ValueError):
            return None
        wanted_county = None
        if "County," in params.get("q", ""):
            wanted_county = normalize_place_name(params["q"].split(",")[1])   # "Tioga County"
        for r in results:
            address = r.get("address", {})
            # Safety checks: must be in the requested state (and county, when we named one).
            if address.get("ISO3166-2-lvl4") != f"US-{state}":
                continue
            if wanted_county and normalize_place_name(address.get("county", "")) != wanted_county:
                continue
            return {
                "city": city, "state": state,
                "lat": f"{float(r['lat']):.5f}", "lon": f"{float(r['lon']):.5f}",
                "matched_name": r.get("display_name", "")[:120],
            }
        return None
