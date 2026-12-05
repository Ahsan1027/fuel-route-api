"""Turn the user's start/finish input into US coordinates.

Accepted inputs, tried in this order:
  1. Coordinates   "41.8781,-87.6298"  or  {"lat": 41.8781, "lon": -87.6298}   -> 0 API calls
  2. City + state  "Chicago, IL" / "Chicago IL" / "Chicago, Illinois"           -> 0 API calls
  3. City only     "Albuquerque" (only if the name exists in exactly one state)  -> 0 API calls
  4. Anything else (street address, ZIP, landmark) -> Nominatim geocoder        -> 1 API call (cached)

Every result must be inside the USA, otherwise a LocationError (HTTP 400) is raised.
"""

import hashlib
import re
from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from route_planner.exceptions import LocationError
from route_planner.geo_names import STATE_NAME_TO_CODE, US_STATES
from route_planner.services.places import find_place, find_place_any_state, nearest_place

# The fuel price data covers the contiguous USA only; Alaska needs a drive through Canada
# and Hawaii cannot be reached by road.
UNSUPPORTED_STATES = {"AK": "Alaska", "HI": "Hawaii"}

_COORDS = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*$")


@dataclass(frozen=True)
class ResolvedLocation:
    query: str           # what the caller sent
    label: str           # human readable, e.g. "Chicago, IL"
    lat: float
    lon: float
    method: str          # coordinates | city_state | city | geocoder
    external_api_calls: int = 0

    def as_dict(self) -> dict:
        return {"query": self.query, "label": self.label, "lat": round(self.lat, 6),
                "lon": round(self.lon, 6), "resolved_by": self.method}


def resolve_location(value, field: str) -> ResolvedLocation:
    """Resolve one start/finish value. `field` ("start"/"finish") is used in error messages."""
    if isinstance(value, dict):
        lat = value.get("lat", value.get("latitude"))
        lon = value.get("lon", value.get("lng", value.get("longitude")))
        if lat is None or lon is None:
            raise LocationError(f"'{field}' object needs 'lat' and 'lon'.")
        try:
            return _from_coordinates(float(lat), float(lon), f"{lat},{lon}", field)
        except (TypeError, ValueError):
            raise LocationError(f"'{field}' lat/lon must be numbers.")

    if not isinstance(value, str) or not value.strip():
        raise LocationError(f"'{field}' is required, e.g. \"Chicago, IL\" or \"41.8781,-87.6298\".")
    text = " ".join(value.split())
    if len(text) > 200:
        raise LocationError(f"'{field}' is too long.")

    match = _COORDS.match(text)
    if match:
        return _from_coordinates(float(match.group(1)), float(match.group(2)), text, field)

    city, state, region = _split_city_state(text)
    if region and not state:
        raise LocationError(f"'{field}' \"{text}\": \"{region}\" is not a US state. Locations must be in the USA.")
    if state:
        _check_supported_state(state, field)
        place = find_place(city, state)
        if place:
            return ResolvedLocation(text, f"{place.name}, {place.state}", place.lat, place.lon, "city_state")
        return _from_geocoder(text, field, city=city, state=state)
    if city:
        matches = find_place_any_state(city)
        if len(matches) == 1:
            p = matches[0]
            _check_supported_state(p.state, field)
            return ResolvedLocation(text, f"{p.name}, {p.state}", p.lat, p.lon, "city")
        if len(matches) > 1:
            states = sorted(p.state for p in matches)
            raise LocationError(
                f"'{field}' \"{text}\" exists in {len(states)} states ({', '.join(states[:10])}"
                f"{'...' if len(states) > 10 else ''}). Add the state, e.g. \"{text}, {states[0]}\"."
            )

    return _from_geocoder(text, field)


def _split_city_state(text: str) -> tuple[str, str | None, str | None]:
    """Return (city, state_code, region_text).

    "Chicago, IL" / "Chicago IL" / "Chicago, Illinois" / "Chicago, IL, USA" -> ("Chicago", "IL", "IL")
    "Toronto, ON" -> ("Toronto", None, "ON")   (a 2-letter region that is not a US state)
    "1600 Pennsylvania Ave NW, Washington" -> (whole text, None, None)  (free-form address)
    """
    cleaned = re.sub(r"[,\s]+(usa|us|united states( of america)?)\.?$", "", text, flags=re.IGNORECASE).strip(" ,")
    if "," in cleaned:
        city, _, tail = cleaned.rpartition(",")
        tail = tail.strip().rstrip(".")
        code = _state_code(tail)
        if code:
            return city.strip(), code, tail
        if re.fullmatch(r"[A-Za-z]{2}", tail):
            return city.strip(), None, tail.upper()
        return cleaned, None, None
    # No comma: try the last one or two words as the state ("Chicago IL", "Santa Fe New Mexico").
    words = cleaned.split()
    for n in (2, 1):
        if len(words) > n:
            code = _state_code(" ".join(words[-n:]))
            if code:
                return " ".join(words[:-n]), code, " ".join(words[-n:])
    return cleaned, None, None


def _check_supported_state(state: str, field: str) -> None:
    if state in UNSUPPORTED_STATES:
        raise LocationError(
            f"'{field}' is in {UNSUPPORTED_STATES[state]}. Only the contiguous USA (lower 48 + DC) is supported: "
            "the fuel price data covers those states and they are connected by road."
        )


def _state_code(text: str) -> str | None:
    t = text.strip().rstrip(".")
    if t.upper() in US_STATES:
        return t.upper()
    return STATE_NAME_TO_CODE.get(t.lower())


def _from_coordinates(a: float, b: float, query: str, field: str) -> ResolvedLocation:
    lat, lon = a, b
    # US latitudes are positive and longitudes negative; accept "lon,lat" by mistake too.
    if lat < 0 < lon:
        lat, lon = lon, lat
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise LocationError(f"'{field}' coordinates are out of range: {query}")
    place, miles = nearest_place(lat, lon)
    if miles > settings.GEOCODER["MAX_MILES_FROM_US_PLACE"]:
        raise LocationError(f"'{field}' ({query}) is not within the USA.")
    _check_supported_state(place.state, field)
    return ResolvedLocation(query, f"near {place.name}, {place.state}", lat, lon, "coordinates")


def _from_geocoder(text: str, field: str, city: str | None = None, state: str | None = None) -> ResolvedLocation:
    """Nominatim lookup (1 external call, cached 30 days).

    With a known state we ask for a settlement (city/town/village) in that state only, so
    "Austin, NM" can never resolve to a street called "Austin Drive".
    """
    cfg = settings.GEOCODER
    if not cfg["FALLBACK_ENABLED"]:
        raise LocationError(f"'{field}' \"{text}\" was not found. Use \"City, ST\" or \"lat,lon\".")

    looks_like_address = bool(city) and (any(ch.isdigit() for ch in city) or "," in city)
    if state and not looks_like_address:
        params = {"city": city, "state": state, "country": "USA", "featureType": "settlement"}
    else:
        params = {"q": text}  # street address / ZIP / landmark (state still verified below)
    params.update({"format": "json", "limit": 1, "countrycodes": "us", "addressdetails": 1})

    cache_key = "geocode:" + hashlib.sha256(repr(sorted(params.items())).lower().encode()).hexdigest()
    cached = cache.get(cache_key)
    if cached:
        return ResolvedLocation(text, cached["label"], cached["lat"], cached["lon"], "geocoder", 0)

    try:
        resp = requests.get(cfg["NOMINATIM_URL"], params=params, headers={"User-Agent": cfg["USER_AGENT"]},
                            timeout=cfg["TIMEOUT_SECONDS"])
        resp.raise_for_status()
        results = resp.json()
    except (requests.RequestException, ValueError):
        raise LocationError(f"'{field}' \"{text}\" could not be looked up right now. Try \"City, ST\" or \"lat,lon\".")

    where = f"in {state}" if state else "in the USA"
    if not results:
        raise LocationError(f"'{field}' \"{text}\" was not found {where}.")
    r = results[0]
    found_state = r.get("address", {}).get("ISO3166-2-lvl4", "").removeprefix("US-")
    if r.get("address", {}).get("country_code") != "us" or (state and found_state != state):
        raise LocationError(f"'{field}' \"{text}\" was not found {where}.")
    _check_supported_state(found_state, field)

    lat, lon = float(r["lat"]), float(r["lon"])
    label = r.get("display_name", text)[:120]
    cache.set(cache_key, {"label": label, "lat": lat, "lon": lon}, timeout=60 * 60 * 24 * 30)
    return ResolvedLocation(text, label, lat, lon, "geocoder", 1)
