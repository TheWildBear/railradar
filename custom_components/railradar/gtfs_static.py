"""Build a compact SQLite index of all trips passing a configured point.

Input: the two Germany-wide DELFI/gtfs.de ZIP archives (FV + RV, each with
``shapes.txt``). Output: one SQLite database per point, containing only the
corridor data relevant for that point.

Build steps per feed
--------------------
1. **Scan shapes (pass 1):** stream ``shapes.txt`` and project every segment
   onto the target coordinate. Shapes whose minimum distance is within the
   detection radius are recorded with distance along the shape, crossing
   point and bearing.
2. **Store shapes (pass 2):** stream the file again and keep the complete
   polylines only for candidate shapes. Candidate IDs are needed for map
   position interpolation later.
3. **Trips/routes/agencies:** keep trips using candidate shapes; derive line,
   category group and operator name.
4. **Calendar:** store weekly rules and exception dates (``calendar.txt`` /
   ``calendar_dates.txt``).
5. **Stop times:** keep stops of candidate trips, interpolate the scheduled
   passing time from the surrounding stop departure/arrival times, and store
   all stops (needed for map interpolation and OpenBoards anchor planning).
6. **Atomic swap:** write ``index.sqlite.building`` and rename it.

The module is synchronous on purpose and runs in an executor thread.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import sqlite3
import time
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from .const import (
    CATEGORY_LONG_DISTANCE,
    CATEGORY_OTHER,
    CATEGORY_REGIONAL,
    CATEGORY_SBAHN,
)
from .geo import EARTH_RADIUS_M, bearing_deg, haversine_m
from .models import (
    CalendarData,
    CalendarRule,
    Crossing,
    IndexMeta,
    StopTime,
    TripRecord,
)

_LOGGER = logging.getLogger(__name__)

SHAPE_NEAR_MARGIN_M = 100.0

SCHEMA = """
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE shapes (
    shape_id TEXT PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE trips (
    trip_key TEXT PRIMARY KEY,
    feed TEXT NOT NULL,
    trip_id TEXT NOT NULL,
    service_key TEXT NOT NULL,
    shape_id TEXT NOT NULL,
    line TEXT NOT NULL,
    category TEXT NOT NULL,
    category_group TEXT NOT NULL,
    operator TEXT NOT NULL,
    route_type INTEGER NOT NULL,
    crossing_dist REAL NOT NULL,
    crossing_lat REAL NOT NULL,
    crossing_lon REAL NOT NULL,
    crossing_bearing REAL NOT NULL,
    pass_secs REAL NOT NULL,
    prev_seq INTEGER NOT NULL,
    next_seq INTEGER NOT NULL,
    prev_dep_secs REAL NOT NULL,
    next_arr_secs REAL NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL
);
CREATE INDEX idx_trips_service ON trips(service_key);
CREATE TABLE stops (
    trip_key TEXT NOT NULL,
    seq INTEGER NOT NULL,
    stop_id TEXT NOT NULL,
    name TEXT NOT NULL,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    arr_secs REAL NOT NULL,
    dep_secs REAL NOT NULL,
    dist REAL NOT NULL,
    pickup INTEGER NOT NULL,
    drop_off INTEGER NOT NULL,
    PRIMARY KEY (trip_key, seq)
);
CREATE TABLE calendar_rules (
    service_key TEXT PRIMARY KEY,
    weekdays INTEGER NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL
);
CREATE TABLE calendar_exceptions (
    service_key TEXT NOT NULL,
    day TEXT NOT NULL,
    exception INTEGER NOT NULL,
    PRIMARY KEY (service_key, day)
);
"""

_LONG_DISTANCE_PREFIXES = (
    "ICE",
    "ECE",
    "IC",
    "EC",
    "RJX",
    "RJ",
    "TGV",
    "THA",
    "ES",
    "NJ",
    "EN",
    "FLX",
    "HKX",
    "WEST",
    "MET",
    "D",
    "EUR",
    "RAILJET",
)


def clean_operator(value: str) -> str:
    """Strip DB internal agency numbers such as ``800725 ``."""
    return re.sub(r"^[0-9A-Za-z]*\d[0-9A-Za-z]*\s+", "", value or "").strip()


def infer_category(
    line: str, long_name: str, route_type: int, operator: str = ""
) -> tuple[str, str]:
    """Return ``(display_category, broad_group)`` for a route."""
    raw = (line or long_name or "").strip()
    upper = raw.upper()
    compact = upper.replace(" ", "")
    operator_upper = operator.upper()

    if operator_upper.startswith("SNCF"):
        return "TGV", CATEGORY_LONG_DISTANCE
    for prefix in _LONG_DISTANCE_PREFIXES:
        if compact.startswith(prefix):
            # "D" and "EUR" are only meaningful when followed by a digit/space
            # (e.g. "D 123", "EUR 123"), otherwise they are ordinary words.
            if prefix in {"D", "EUR"} and not re.match(rf"^{prefix}\s*\d", upper):
                continue
            display = "RJ" if prefix == "RAILJET" else prefix
            return display, CATEGORY_LONG_DISTANCE
    if re.match(r"^S\s*\d", upper) or route_type == 109:
        return "S", CATEGORY_SBAHN
    if compact.startswith("IRE"):
        return "IRE", CATEGORY_REGIONAL
    if compact.startswith("RE"):
        return "RE", CATEGORY_REGIONAL
    if compact.startswith("RB"):
        return "RB", CATEGORY_REGIONAL
    if "S-BAHN" in operator_upper:
        return "S", CATEGORY_SBAHN
    if route_type == 2 and (compact.startswith("R") and any(c.isdigit() for c in raw)):
        return "R", CATEGORY_REGIONAL
    return "Zug", CATEGORY_OTHER


def parse_time(value: str) -> float | None:
    """Parse a GTFS time (``HH:MM:SS``, possibly > 24h) into seconds."""
    if not value:
        return None
    try:
        hours, minutes, seconds = value.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + int(seconds)
    except (ValueError, AttributeError):
        return None


def parse_date(value: str) -> date | None:
    """Parse a GTFS ``YYYYMMDD`` date (or an ISO ``YYYY-MM-DD`` date)."""
    if not value:
        return None
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except (ValueError, TypeError):
            continue
    return None


def parse_float(value: Any) -> float | None:
    """Parse a float, returning ``None`` for blank/invalid values."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_int(value: Any, default: int = 0) -> int:
    """Parse an int with a default."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _iter_csv(zip_file: ZipFile, name: str) -> Iterator[dict[str, str]]:
    """Stream a CSV file from a GTFS zip archive."""
    try:
        raw = zip_file.open(name)
    except KeyError:
        return
    with raw:
        text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
        yield from csv.DictReader(text)


def read_feed_version(feed_path: Path) -> str:
    """Read ``feed_version`` from ``feed_info.txt`` if available."""
    try:
        with ZipFile(feed_path) as zf:
            for row in _iter_csv(zf, "feed_info.txt"):
                version = (row.get("feed_version") or "").strip()
                if version:
                    return version
    except (OSError, KeyError):
        pass
    return ""


@dataclass(slots=True)
class _ShapeAccumulator:
    shape_id: str | None = None
    prev_xy: tuple[float, float] | None = None
    prev_dist: float | None = None
    prev_latlon: tuple[float, float] | None = None
    best_dist: float = float("inf")
    best: tuple[float, float, float, float] | None = None  # lat, lon, along, bearing
    total_dist: float = 0.0


def _scan_shapes(
    feed_path: Path, target_lat: float, target_lon: float, radius: float
) -> dict[str, Crossing]:
    """First pass: find shapes that pass within ``radius`` of the target."""
    kx = math_cos(target_lat)
    radius_sq = radius * radius
    crossings: dict[str, Crossing] = {}
    acc = _ShapeAccumulator()

    def finish() -> None:
        if acc.shape_id is not None and acc.best is not None:
            if acc.best_dist <= radius:
                lat, lon, along, bearing = acc.best
                existing = crossings.get(acc.shape_id)
                if (
                    existing is None
                    or haversine_m(target_lat, target_lon, lat, lon)
                    < haversine_m(target_lat, target_lon, existing.lat, existing.lon)
                ):
                    crossings[acc.shape_id] = Crossing(
                        dist=along, lat=lat, lon=lon, bearing=bearing
                    )
        acc.shape_id = None
        acc.prev_xy = None
        acc.prev_dist = None
        acc.prev_latlon = None
        acc.best_dist = float("inf")
        acc.best = None
        acc.total_dist = 0.0

    with ZipFile(feed_path) as zf:
        for row in _iter_csv(zf, "shapes.txt"):
            shape_id = row.get("shape_id") or ""
            lat = parse_float(row.get("shape_pt_lat"))
            lon = parse_float(row.get("shape_pt_lon"))
            if lat is None or lon is None:
                continue
            if shape_id != acc.shape_id:
                finish()
                acc.shape_id = shape_id
            dist_field = parse_float(row.get("shape_dist_traveled"))
            if dist_field is None:
                if acc.prev_latlon is not None:
                    # Lazy fallback: haversine on demand is only used by
                    # feeds without shape_dist_traveled.
                    from .geo import haversine_m

                    acc.total_dist += haversine_m(
                        acc.prev_latlon[0], acc.prev_latlon[1], lat, lon
                    )
                dist = acc.total_dist
            else:
                dist = dist_field
                acc.total_dist = dist
            x = math_radians(lon - target_lon) * EARTH_RADIUS_M * kx
            y = math_radians(lat - target_lat) * EARTH_RADIUS_M
            prev_xy = acc.prev_xy
            if prev_xy is not None and acc.prev_latlon is not None and acc.prev_dist is not None:
                ax, ay = prev_xy
                bx, by = x, y
                dx = bx - ax
                dy = by - ay
                length_sq = dx * dx + dy * dy
                if length_sq > 0:
                    t = -(ax * dx + ay * dy) / length_sq
                    t = max(0.0, min(1.0, t))
                else:
                    t = 0.0
                cx = ax + t * dx
                cy = ay + t * dy
                distance_sq = cx * cx + cy * cy
                if distance_sq <= radius_sq and distance_sq < acc.best_dist * acc.best_dist:
                    plat0, plon0 = acc.prev_latlon
                    plat = plat0 + (lat - plat0) * t
                    plon = target_lon + (lon - target_lon) * t
                    along = acc.prev_dist + (dist - acc.prev_dist) * t
                    bearing = bearing_deg(plat0, plon0, lat, lon)
                    acc.best_dist = distance_sq**0.5
                    acc.best = (plat, plon, along, bearing)
            # Also check the vertex (handles single-point shapes and endpoints).
            distance_sq = x * x + y * y
            if distance_sq <= radius_sq and distance_sq < acc.best_dist * acc.best_dist:
                acc.best_dist = distance_sq**0.5
                acc.best = (lat, lon, dist, acc.best[3] if acc.best else 0.0)
            acc.prev_xy = (x, y)
            acc.prev_dist = dist
            acc.prev_latlon = (lat, lon)
    finish()
    return crossings


def math_radians(value: float) -> float:
    """Local wrapper so the hot loop uses one lookup."""
    return value * (3.141592653589793 / 180.0)


def math_cos(lat: float) -> float:
    """Cosine of a latitude in degrees."""
    import math

    return math.cos(math.radians(lat))


def _store_shapes(
    conn: sqlite3.Connection,
    feed_path: Path,
    candidates: dict[str, Crossing],
) -> set[str]:
    """Second pass: store full polylines for the candidate shapes."""
    found: set[str] = set()
    batch: list[tuple[str, str]] = []
    shape_id: str | None = None
    points: list[list[float]] = []

    def flush_shape() -> None:
        if shape_id is None or shape_id not in candidates:
            return
        crossing = candidates[shape_id]
        # Keep the polyline complete; downstream code interpolates positions
        # and needs the full route, not just the section around the point.
        if not points:
            return
        found.add(shape_id)
        batch.append(
            (
                shape_id,
                json.dumps(
                    {
                        "points": points,
                        "crossing": {
                            "dist": crossing.dist,
                            "lat": crossing.lat,
                            "lon": crossing.lon,
                            "bearing": crossing.bearing,
                        },
                    },
                    separators=(",", ":"),
                ),
            )
        )
        if len(batch) >= 50:
            conn.executemany("INSERT OR REPLACE INTO shapes(shape_id, data) VALUES (?, ?)", batch)
            batch.clear()

    with ZipFile(feed_path) as zf:
        for row in _iter_csv(zf, "shapes.txt"):
            sid = row.get("shape_id") or ""
            lat = parse_float(row.get("shape_pt_lat"))
            lon = parse_float(row.get("shape_pt_lon"))
            if lat is None or lon is None:
                continue
            if sid != shape_id:
                flush_shape()
                shape_id = sid
                points = []
            if sid in candidates:
                dist = parse_float(row.get("shape_dist_traveled"))
                if dist is None:
                    dist = (
                        _haversine_last(points, lat, lon) if points else 0.0
                    )
                points.append([round(lat, 6), round(lon, 6), round(dist, 2)])
    flush_shape()
    if batch:
        conn.executemany("INSERT OR REPLACE INTO shapes(shape_id, data) VALUES (?, ?)", batch)
    return found


def _haversine_last(points: list[list[float]], lat: float, lon: float) -> float:

    last = points[-1]
    return last[2] + haversine_m(last[0], last[1], lat, lon)


def _load_stops(zf: ZipFile) -> dict[str, tuple[str, float, float]]:
    stops: dict[str, tuple[str, float, float]] = {}
    for row in _iter_csv(zf, "stops.txt"):
        stop_id = row.get("stop_id") or ""
        lat = parse_float(row.get("stop_lat"))
        lon = parse_float(row.get("stop_lon"))
        if not stop_id or lat is None or lon is None:
            continue
        stops[stop_id] = ((row.get("stop_name") or stop_id).strip(), lat, lon)
    return stops


def _load_lookups(
    zf: ZipFile,
) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    agencies = {
        row.get("agency_id") or "": clean_operator(row.get("agency_name") or "")
        for row in _iter_csv(zf, "agency.txt")
    }
    routes = {
        row.get("route_id") or "": row for row in _iter_csv(zf, "routes.txt")
    }
    return routes, agencies


def _load_calendar(conn: sqlite3.Connection, zf: ZipFile, feed: str) -> None:
    for row in _iter_csv(zf, "calendar.txt"):
        service_id = row.get("service_id") or ""
        start = parse_date(row.get("start_date") or "")
        end = parse_date(row.get("end_date") or "")
        if not service_id or start is None or end is None:
            continue
        weekdays = 0
        for bit, day_name in enumerate(
            ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        ):
            if (row.get(day_name) or "").strip() == "1":
                weekdays |= 1 << bit
        conn.execute(
            "INSERT OR REPLACE INTO calendar_rules(service_key, weekdays, start_date, end_date) VALUES (?, ?, ?, ?)",
            (f"{feed}:{service_id}", weekdays, start.isoformat(), end.isoformat()),
        )
    for row in _iter_csv(zf, "calendar_dates.txt"):
        service_id = row.get("service_id") or ""
        day = parse_date(row.get("date") or "")
        exception = parse_int(row.get("exception_type"), 0)
        if not service_id or day is None or exception not in (1, 2):
            continue
        conn.execute(
            "INSERT OR REPLACE INTO calendar_exceptions(service_key, day, exception) VALUES (?, ?, ?)",
            (f"{feed}:{service_id}", day.isoformat(), exception),
        )


@dataclass(slots=True)
class _RawTrip:
    trip_key: str
    feed: str
    trip_id: str
    service_key: str
    shape_id: str
    route_id: str


def _build_feed(
    conn: sqlite3.Connection,
    feed: str,
    feed_path: Path,
    target_lat: float,
    target_lon: float,
    radius: float,
) -> tuple[int, int]:
    """Index one GTFS feed. Returns ``(trips_written, shapes_written)``."""
    started = time.monotonic()
    candidates = _scan_shapes(feed_path, target_lat, target_lon, radius)
    _LOGGER.debug("Feed %s: %d candidate shapes", feed, len(candidates))
    with ZipFile(feed_path) as zf:
        stored_shapes = _store_shapes(conn, feed_path, candidates)
    candidates = {sid: c for sid, c in candidates.items() if sid in stored_shapes}
    if not candidates:
        return 0, 0

    trip_stops: dict[str, list[StopTime]] = defaultdict(list)
    trips: dict[str, _RawTrip] = {}
    trip_shape: dict[str, str] = {}

    with ZipFile(feed_path) as zf:
        stops_lookup = _load_stops(zf)
        routes, agencies = _load_lookups(zf)
        _load_calendar(conn, zf, feed)

        for row in _iter_csv(zf, "trips.txt"):
            shape_id = row.get("shape_id") or ""
            if shape_id not in candidates:
                continue
            trip_id = row.get("trip_id") or ""
            route_id = row.get("route_id") or ""
            service_id = row.get("service_id") or ""
            if not trip_id or not route_id or not service_id:
                continue
            trip_key = f"{feed}:{trip_id}"
            trips[trip_key] = _RawTrip(
                trip_key=trip_key,
                feed=feed,
                trip_id=trip_id,
                service_key=f"{feed}:{service_id}",
                shape_id=shape_id,
                route_id=route_id,
            )
            trip_shape[trip_key] = shape_id
        if not trips:
            return 0, len(candidates)

        for row in _iter_csv(zf, "stop_times.txt"):
            trip_id = row.get("trip_id") or ""
            trip_key = f"{feed}:{trip_id}"
            if trip_key not in trips:
                continue
            seq = parse_int(row.get("stop_sequence"), -1)
            stop_id = row.get("stop_id") or ""
            if seq < 0 or stop_id not in stops_lookup:
                continue
            arr = parse_time(row.get("arrival_time") or "")
            dep = parse_time(row.get("departure_time") or "")
            if arr is None:
                arr = dep
            if dep is None:
                dep = arr
            dist = parse_float(row.get("shape_dist_traveled"))
            if arr is None or dep is None or dist is None:
                continue
            name, lat, lon = stops_lookup[stop_id]
            trip_stops[trip_key].append(
                StopTime(
                    seq=seq,
                    stop_id=stop_id,
                    name=name,
                    lat=lat,
                    lon=lon,
                    arr_secs=arr,
                    dep_secs=dep,
                    dist=dist,
                    pickup=parse_int(row.get("pickup_type"), 0),
                    drop_off=parse_int(row.get("drop_off_type"), 0),
                )
            )

    trip_rows: list[tuple[Any, ...]] = []
    stop_rows: list[tuple[Any, ...]] = []
    for trip_key, raw in trips.items():
        stops = sorted(trip_stops.get(trip_key, ()), key=lambda s: s.seq)
        if len(stops) < 2:
            continue
        crossing = candidates[raw.shape_id]
        prev_stop: StopTime | None = None
        next_stop: StopTime | None = None
        for idx in range(len(stops) - 1):
            a = stops[idx]
            b = stops[idx + 1]
            if a.dist <= crossing.dist <= b.dist and b.dist > a.dist:
                prev_stop, next_stop = a, b
                break
        if prev_stop is None or next_stop is None:
            # The shape reaches the point outside the served stop range
            # (e.g. depot access tracks) - not a passenger passage.
            continue
        frac = (crossing.dist - prev_stop.dist) / (next_stop.dist - prev_stop.dist)
        pass_secs = prev_stop.dep_secs + frac * (
            next_stop.arr_secs - prev_stop.dep_secs
        )
        route = routes.get(raw.route_id, {})
        line = (route.get("route_short_name") or route.get("route_long_name") or "").strip()
        long_name = (route.get("route_long_name") or "").strip()
        route_type = parse_int(route.get("route_type"), 2)
        operator = agencies.get(route.get("agency_id") or "", "").strip()
        category, group = infer_category(line, long_name, route_type, operator)
        if not line:
            line = category
        trip_rows.append(
            (
                trip_key,
                feed,
                raw.trip_id,
                raw.service_key,
                raw.shape_id,
                line,
                category,
                group,
                operator or "Unbekannt",
                route_type,
                crossing.dist,
                crossing.lat,
                crossing.lon,
                crossing.bearing,
                pass_secs,
                prev_stop.seq,
                next_stop.seq,
                prev_stop.dep_secs,
                next_stop.arr_secs,
                stops[0].name,
                stops[-1].name,
            )
        )
        for stop in stops:
            stop_rows.append(
                (
                    trip_key,
                    stop.seq,
                    stop.stop_id,
                    stop.name,
                    stop.lat,
                    stop.lon,
                    stop.arr_secs,
                    stop.dep_secs,
                    stop.dist,
                    stop.pickup,
                    stop.drop_off,
                )
            )

    conn.executemany(
        """
        INSERT OR REPLACE INTO trips(
            trip_key, feed, trip_id, service_key, shape_id, line, category,
            category_group, operator, route_type, crossing_dist, crossing_lat,
            crossing_lon, crossing_bearing, pass_secs, prev_seq, next_seq,
            prev_dep_secs, next_arr_secs, origin, destination
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        trip_rows,
    )
    for start in range(0, len(stop_rows), 5000):
        conn.executemany(
            """
            INSERT OR REPLACE INTO stops(
                trip_key, seq, stop_id, name, lat, lon, arr_secs, dep_secs,
                dist, pickup, drop_off
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            stop_rows[start : start + 5000],
        )
    _LOGGER.debug(
        "Feed %s: %d trips, %d stops indexed in %.1fs",
        feed,
        len(trip_rows),
        len(stop_rows),
        time.monotonic() - started,
    )
    return len(trip_rows), len(candidates)


def build_point_index(
    feed_paths: dict[str, Path],
    target_lat: float,
    target_lon: float,
    radius: float,
    out_path: Path,
) -> IndexMeta:
    """Build a new SQLite index for one point and atomically swap it in."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".building")
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            Path(str(tmp_path) + suffix).unlink()
        except FileNotFoundError:
            pass
    conn = sqlite3.connect(tmp_path)
    total_trips = 0
    total_shapes = 0
    versions: list[str] = []
    try:
        conn.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;")
        conn.executescript(SCHEMA)
        with conn:
            for feed, path in feed_paths.items():
                version = read_feed_version(path)
                if version:
                    versions.append(f"{feed}:{version}")
                trips, shapes = _build_feed(
                    conn, feed, Path(path), target_lat, target_lon, radius
                )
                total_trips += trips
                total_shapes += shapes
            built_at = time.time()
            meta = {
                "built_at": str(built_at),
                "latitude": str(target_lat),
                "longitude": str(target_lon),
                "radius": str(radius),
                "feed_version": ", ".join(versions),
                "feed_checked_at": str(built_at),
                "trip_count": str(total_trips),
                "shape_count": str(total_shapes),
                "source": "DELFI / gtfs.de",
            }
            conn.executemany(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", meta.items()
            )
        conn.execute("PRAGMA optimize")
    except BaseException:
        conn.close()
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise
    conn.close()
    os.replace(tmp_path, out_path)
    return IndexMeta(
        built_at=built_at,
        latitude=target_lat,
        longitude=target_lon,
        radius=radius,
        feed_version=meta["feed_version"],
        feed_checked_at=built_at,
        trip_count=total_trips,
        shape_count=total_shapes,
    )


def read_meta(conn: sqlite3.Connection) -> IndexMeta:
    """Read the index metadata from an open database."""
    rows = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    return IndexMeta(
        built_at=float(rows.get("built_at", "0")),
        latitude=float(rows.get("latitude", "0")),
        longitude=float(rows.get("longitude", "0")),
        radius=float(rows.get("radius", "0")),
        feed_version=rows.get("feed_version", ""),
        feed_checked_at=float(rows.get("feed_checked_at", "0")),
        trip_count=int(rows.get("trip_count", "0")),
        shape_count=int(rows.get("shape_count", "0")),
        source=rows.get("source", "DELFI / gtfs.de"),
    )


def _row_to_trip(row: sqlite3.Row, stops: list[StopTime]) -> TripRecord:
    return TripRecord(
        trip_key=row["trip_key"],
        feed=row["feed"],
        trip_id=row["trip_id"],
        service_key=row["service_key"],
        shape_id=row["shape_id"],
        line=row["line"],
        category=row["category"],
        category_group=row["category_group"],
        operator=row["operator"],
        route_type=row["route_type"],
        crossing=Crossing(
            dist=row["crossing_dist"],
            lat=row["crossing_lat"],
            lon=row["crossing_lon"],
            bearing=row["crossing_bearing"],
        ),
        pass_secs=row["pass_secs"],
        prev_seq=row["prev_seq"],
        next_seq=row["next_seq"],
        prev_dep_secs=row["prev_dep_secs"],
        next_arr_secs=row["next_arr_secs"],
        origin=row["origin"],
        destination=row["destination"],
        stops=tuple(stops),
    )


def _chunks(values: Iterable[str], size: int = 400) -> Iterator[list[str]]:
    batch: list[str] = []
    for value in values:
        batch.append(value)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def load_calendar(conn: sqlite3.Connection) -> CalendarData:
    """Load the service calendar from an index."""
    conn.row_factory = sqlite3.Row
    calendar = CalendarData()
    for row in conn.execute(
        "SELECT service_key, weekdays, start_date, end_date FROM calendar_rules"
    ):
        start = parse_date(row["start_date"])
        end = parse_date(row["end_date"])
        if start is None or end is None:
            continue
        calendar.rules[row["service_key"]] = CalendarRule(
            service_key=row["service_key"],
            weekdays=int(row["weekdays"]),
            start_date=start,
            end_date=end,
        )
    for row in conn.execute("SELECT service_key, day, exception FROM calendar_exceptions"):
        day = parse_date(row["day"])
        if day is None:
            continue
        calendar.exceptions.setdefault(row["service_key"], {})[day] = int(
            row["exception"]
        )
    return calendar


def load_trips_for_services(
    conn: sqlite3.Connection, service_keys: set[str], *, with_stops: bool = True
) -> dict[str, TripRecord]:
    """Load all trips (and stops) for a set of service keys."""
    if not service_keys:
        return {}
    conn.row_factory = sqlite3.Row
    trip_rows: dict[str, sqlite3.Row] = {}
    for chunk in _chunks(sorted(service_keys)):
        placeholders = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT * FROM trips WHERE service_key IN ({placeholders})", chunk
        ):
            trip_rows[row["trip_key"]] = row
    if not trip_rows:
        return {}
    stops_by_trip: dict[str, list[StopTime]] = defaultdict(list)
    if with_stops:
        keys = list(trip_rows)
        for chunk in _chunks(keys):
            placeholders = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"""
                SELECT trip_key, seq, stop_id, name, lat, lon, arr_secs, dep_secs,
                       dist, pickup, drop_off
                FROM stops WHERE trip_key IN ({placeholders})
                ORDER BY trip_key, seq
                """,
                chunk,
            ):
                stops_by_trip[row["trip_key"]].append(
                    StopTime(
                        seq=row["seq"],
                        stop_id=row["stop_id"],
                        name=row["name"],
                        lat=row["lat"],
                        lon=row["lon"],
                        arr_secs=row["arr_secs"],
                        dep_secs=row["dep_secs"],
                        dist=row["dist"],
                        pickup=row["pickup"],
                        drop_off=row["drop_off"],
                    )
                )
    return {
        key: _row_to_trip(row, stops_by_trip.get(key, []))
        for key, row in trip_rows.items()
    }


def load_shape(conn: sqlite3.Connection, shape_id: str) -> tuple[list[tuple[float, float, float]], Crossing] | None:
    """Load one stored shape geometry."""
    row = conn.execute("SELECT data FROM shapes WHERE shape_id = ?", (shape_id,)).fetchone()
    if row is None:
        return None
    data = json.loads(row[0])
    crossing = Crossing(**data["crossing"])
    points = [(float(p[0]), float(p[1]), float(p[2])) for p in data["points"]]
    return points, crossing


def remove_index(path: Path) -> None:
    """Delete an index and its sidecar files."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            Path(str(path) + suffix).unlink()
        except FileNotFoundError:
            pass


def utc_now_iso() -> str:
    """Current UTC time as ISO string (helper for metadata)."""
    return datetime.now(UTC).isoformat()
