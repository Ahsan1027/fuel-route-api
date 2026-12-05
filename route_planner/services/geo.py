"""Small geometry helpers (great-circle distances in miles)."""

import math

import numpy as np

EARTH_RADIUS_MILES = 3958.7613
METERS_PER_MILE = 1609.344


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line distance on the Earth's surface between two points, in miles."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(a))


def haversine_miles_np(lat1, lon1, lat2, lon2) -> np.ndarray:
    """Vectorised haversine: any argument may be a numpy array (broadcasting applies)."""
    lat1, lon1, lat2, lon2 = (np.radians(np.asarray(x, dtype=float)) for x in (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def simplify_line(points: np.ndarray, tolerance_miles: float = 0.03) -> np.ndarray:
    """Douglas-Peucker simplification of an (N, 2) [lat, lon] line.

    Keeps the shape within `tolerance_miles` (0.03 mi ~ 50 m) while dropping most points,
    so the route can be drawn on a map without sending tens of thousands of coordinates.
    """
    n = len(points)
    if n <= 2:
        return points.copy()
    # Flat projection in miles (accurate enough over short distances between kept points).
    mean_lat = np.radians(points[:, 0].mean())
    xy = np.column_stack((points[:, 1] * 69.172 * np.cos(mean_lat), points[:, 0] * 69.172))
    keep = np.zeros(n, dtype=bool)
    keep[[0, -1]] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        seg = xy[b] - xy[a]
        rel = xy[a + 1:b] - xy[a]
        length = np.hypot(*seg)
        if length == 0:
            dist = np.hypot(rel[:, 0], rel[:, 1])
        else:
            dist = np.abs(seg[0] * rel[:, 1] - seg[1] * rel[:, 0]) / length
        i = int(np.argmax(dist))
        if dist[i] > tolerance_miles:
            m = a + 1 + i
            keep[m] = True
            stack.extend(((a, m), (m, b)))
    return points[keep]
