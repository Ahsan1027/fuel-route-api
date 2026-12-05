"""Driving route between two points - exactly ONE call to a free routing API.

Providers (chosen by settings.ROUTING["PROVIDER"]):
  * "ors"  - OpenRouteService (free API key). Base URL is api.heigit.org/openrouteservice;
             the old api.openrouteservice.org was retired on 2026-04-28.
  * "osrm" - public OSRM server (no key needed).

Both return the route as an encoded polyline (5-6x smaller than GeoJSON => faster).
Results are cached, so asking for the same trip again makes no external call at all.
"""

import hashlib
from dataclasses import dataclass, field

import numpy as np
import requests
from django.conf import settings
from django.core.cache import cache

from route_planner.exceptions import RouteNotFoundError, RoutingServiceError
from route_planner.services.geo import METERS_PER_MILE

CACHE_SECONDS = 60 * 60 * 6


@dataclass
class Route:
    distance_miles: float
    duration_hours: float
    points: np.ndarray          # shape (N, 2): [lat, lon] along the road, start -> finish
    provider: str
    from_cache: bool = False
    external_api_calls: int = field(default=1)


def decode_polyline(encoded: str, precision: int) -> np.ndarray:
    """Decode a Google encoded polyline into an (N, 2) array of [lat, lon]."""
    coords, index, lat, lon = [], 0, 0, 0
    length = len(encoded)
    while index < length:
        for axis in (0, 1):
            shift = result = 0
            while True:
                byte = ord(encoded[index]) - 63
                index += 1
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if axis == 0:
                lat += delta
            else:
                lon += delta
        coords.append((lat, lon))
    return np.asarray(coords, dtype=float).reshape(-1, 2) / (10 ** precision)


def get_route(start_lat: float, start_lon: float, end_lat: float, end_lon: float) -> Route:
    cfg = settings.ROUTING
    provider = cfg["PROVIDER"]
    key_src = f"{provider}:{start_lat:.5f},{start_lon:.5f}:{end_lat:.5f},{end_lon:.5f}"
    cache_key = "route:" + hashlib.sha256(key_src.encode()).hexdigest()

    cached = cache.get(cache_key)
    if cached:
        return Route(cached["distance_miles"], cached["duration_hours"], np.asarray(cached["points"]),
                     provider, from_cache=True, external_api_calls=0)

    if provider == "ors":
        route = _ors_route(cfg, start_lat, start_lon, end_lat, end_lon)
    elif provider == "osrm":
        route = _osrm_route(cfg, start_lat, start_lon, end_lat, end_lon)
    else:
        raise RoutingServiceError(f"Unknown ROUTING_PROVIDER '{provider}' (use 'ors' or 'osrm').")

    if len(route.points) < 2:
        raise RouteNotFoundError()
    cache.set(cache_key, {"distance_miles": route.distance_miles, "duration_hours": route.duration_hours,
                          "points": route.points.tolist()}, CACHE_SECONDS)
    return route


def _osrm_route(cfg, start_lat, start_lon, end_lat, end_lon) -> Route:
    url = f"{cfg['OSRM_BASE_URL']}/route/v1/driving/{start_lon},{start_lat};{end_lon},{end_lat}"
    params = {"overview": "full", "geometries": "polyline6", "steps": "false", "alternatives": "false"}
    data = _call("GET", url, cfg, params=params)
    if data.get("code") != "Ok" or not data.get("routes"):
        if data.get("code") in {"NoRoute", "NoSegment"}:
            raise RouteNotFoundError()
        raise RoutingServiceError(f"Routing service error: {data.get('message') or data.get('code')}")
    r = data["routes"][0]
    return Route(r["distance"] / METERS_PER_MILE, r["duration"] / 3600, decode_polyline(r["geometry"], 6), "osrm")


def _ors_route(cfg, start_lat, start_lon, end_lat, end_lon) -> Route:
    if not cfg["ORS_API_KEY"]:
        raise RoutingServiceError("ORS_API_KEY is not set (or use ROUTING_PROVIDER=osrm).")
    url = f"{cfg['ORS_BASE_URL']}/v2/directions/{cfg['ORS_PROFILE']}"
    body = {"coordinates": [[start_lon, start_lat], [end_lon, end_lat]], "instructions": False,
            "geometry_simplify": False, "units": "m"}
    headers = {"Authorization": cfg["ORS_API_KEY"], "Content-Type": "application/json"}
    data = _call("POST", url, cfg, json=body, headers=headers)
    if not data.get("routes"):
        raise RouteNotFoundError()
    r = data["routes"][0]
    summary = r.get("summary", {})
    return Route(summary.get("distance", 0) / METERS_PER_MILE, summary.get("duration", 0) / 3600,
                 decode_polyline(r["geometry"], 5), "ors")


def _call(method: str, url: str, cfg, **kwargs) -> dict:
    try:
        resp = requests.request(method, url, timeout=cfg["TIMEOUT_SECONDS"], **kwargs)
    except requests.Timeout:
        raise RoutingServiceError("The routing service timed out. Please try again.")
    except requests.RequestException:
        raise RoutingServiceError()
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if resp.status_code == 200:
        return data
    # Both providers use 400/404 for "no route between these points" (e.g. an island).
    message = str((data.get("error") or {}).get("message", "") if isinstance(data.get("error"), dict)
                  else data.get("message", ""))
    if resp.status_code in (400, 404) and ("route" in message.lower() or data.get("code") in {"NoRoute", "NoSegment"}):
        raise RouteNotFoundError()
    if resp.status_code in (401, 403):
        raise RoutingServiceError("The routing service rejected the API key.")
    if resp.status_code == 429:
        raise RoutingServiceError("The routing service rate limit was reached. Please try again shortly.")
    raise RoutingServiceError(f"Routing service returned HTTP {resp.status_code}.")
