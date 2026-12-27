"""Small, dependency-free geospatial helpers for RailRadar.

RailRadar works in WGS84 degrees but all corridor and distance checks are
done in a local equirectangular approximation (metres east/north of a point),
which is fast and accurate enough for shapes within a few hundred kilometres.
Only functions that are exported for tests use full spherical haversine
distances. Shape points are stored as ``(lat, lon, shape_dist_travelled_m)``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

EARTH_RADIUS_M = 6_371_000.0

Point = tuple[float, float]
ShapePoint = tuple[float, float, float]


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the great-circle distance between two WGS84 points in metres."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the initial bearing from point 1 to point 2 in degrees (0..360)."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlambda = math.radians(lon2 - lon1)
    y = math.sin(dlambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(
        dlambda
    )
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def compass_direction(bearing: float) -> str:
    """Return an eight-point compass direction for a bearing."""
    names = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    return names[int(((bearing % 360.0) + 22.5) // 45.0) % 8]


def project_point_on_segment(
    lat: float,
    lon: float,
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
) -> tuple[float, float]:
    """Project a point onto a short lat/lon segment.

    Returns ``(distance_m, t)`` where ``t`` is the fraction along the segment
    (0..1) of the closest point.
    """
    kx = math.cos(math.radians(lat))
    px = math.radians(lon - lon) * EARTH_RADIUS_M * kx
    py = 0.0
    ax = math.radians(lon1 - lon) * EARTH_RADIUS_M * kx
    ay = math.radians(lat1 - lat) * EARTH_RADIUS_M
    bx = math.radians(lon2 - lon) * EARTH_RADIUS_M * kx
    by = math.radians(lat2 - lat) * EARTH_RADIUS_M
    dx = bx - ax
    dy = by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 0.0:
        return math.hypot(ax, ay), 0.0
    t = ((px - ax) * dx + (py - ay) * dy) / length_sq
    t = max(0.0, min(1.0, t))
    cx = ax + t * dx
    cy = ay + t * dy
    return math.hypot(px - cx, py - cy), t


def nearest_on_shape(
    points: Sequence[ShapePoint], lat: float, lon: float
) -> tuple[float, float, float, float] | None:
    """Find the closest point of a polyline to a target point.

    Returns ``(distance_m, lat, lon, dist_along_m)`` or ``None`` for an empty
    shape. ``dist_along_m`` uses the shape's ``shape_dist_traveled`` values.
    """
    if not points:
        return None
    if len(points) == 1:
        plat, plon, pdist = points[0]
        return haversine_m(lat, lon, plat, plon), plat, plon, pdist

    best: tuple[float, float, float, float] | None = None
    for idx in range(len(points) - 1):
        lat1, lon1, dist1 = points[idx]
        lat2, lon2, dist2 = points[idx + 1]
        distance, t = project_point_on_segment(lat, lon, lat1, lon1, lat2, lon2)
        # Avoid treating far-away segments with the local approximation as close.
        if distance > 200_000.0:
            continue
        if best is None or distance < best[0]:
            plat = lat1 + (lat2 - lat1) * t
            plon = lon1 + (lon2 - lon1) * t
            pdist = dist1 + (dist2 - dist1) * t
            best = (distance, plat, plon, pdist)
    if best is None:
        # Fall back to the nearest vertex for very long segments.
        vertex = min(points, key=lambda p: haversine_m(lat, lon, p[0], p[1]))
        return haversine_m(lat, lon, vertex[0], vertex[1]), vertex[0], vertex[1], vertex[2]
    return best


def shape_position(
    points: Sequence[ShapePoint], dist_along: float
) -> tuple[float, float, float] | None:
    """Interpolate ``(lat, lon, bearing)`` at a distance along a shape."""
    if not points:
        return None
    if dist_along <= points[0][2]:
        lat, lon = points[0][0], points[0][1]
        nxt = points[1] if len(points) > 1 else points[0]
        return lat, lon, bearing_deg(lat, lon, nxt[0], nxt[1])
    if dist_along >= points[-1][2]:
        lat, lon = points[-1][0], points[-1][1]
        prev = points[-2] if len(points) > 1 else points[-1]
        return lat, lon, bearing_deg(prev[0], prev[1], lat, lon)

    # Shapes are sorted by dist_along. Binary search for the bounding segment.
    lo = 0
    hi = len(points) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if points[mid][2] <= dist_along:
            lo = mid
        else:
            hi = mid
    lat1, lon1, dist1 = points[lo]
    lat2, lon2, dist2 = points[hi]
    if dist2 <= dist1:
        frac = 0.0
    else:
        frac = max(0.0, min(1.0, (dist_along - dist1) / (dist2 - dist1)))
    lat = lat1 + (lat2 - lat1) * frac
    lon = lon1 + (lon2 - lon1) * frac
    return lat, lon, bearing_deg(lat1, lon1, lat2, lon2)


def normalize_shape(raw_points: Sequence[Any]) -> list[ShapePoint]:
    """Convert a stored JSON shape into sorted, distance-annotated tuples.

    Accepts rows of ``[lat, lon, dist]``. If the distance is missing or not
    monotonically increasing, cumulative haversine distance is used instead.
    """
    result: list[ShapePoint] = []
    last_dist = -1.0
    cumulative = 0.0
    prev: Point | None = None
    for raw in raw_points:
        lat = float(raw[0])
        lon = float(raw[1])
        if prev is not None:
            cumulative += haversine_m(prev[0], prev[1], lat, lon)
        prev = (lat, lon)
        dist = raw[2] if len(raw) > 2 and raw[2] is not None else cumulative
        dist = float(dist)
        if dist < last_dist:
            dist = cumulative
        last_dist = dist
        result.append((lat, lon, dist))
    return result
