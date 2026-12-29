"""Compute passages at the configured point and live train positions.

``compute_passages``
    Expands the timetable index for yesterday/today/tomorrow service dates,
    applies calendar exceptions, overlays realtime delays/cancellations and
    returns non-cancelled passages in chronological order. Trains remain in
    the list for a short grace period (30 s) after their estimated time, so a
    slightly late realtime update does not make the next train disappear
    immediately. The source label of each passage comes from
    ``RtFeed.sources`` (``openboards``, ``gtfs-rt``, ``gtfs-rt+openboards``
    or ``schedule``).

``compute_map_position`` / ``compute_positions``
    Interpolates the current position of an upcoming train on its route shape
    using the effective stop times. Markers appear briefly while boarding,
    while dwelling at a stop and while running between stops, but only inside
    the configured map radius. Positions are always derived from timetable,
    realtime data and route geometry - never from GPS.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from .geo import compass_direction, haversine_m, shape_position
from .gtfs_rt import crossing_estimate, effective_stop_times
from .gtfs_static import load_calendar, load_trips_for_services
from .models import (
    CalendarData,
    Crossing,
    Passage,
    RtFeed,
    ShapeRecord,
    TrainPosition,
)

BERLIN = ZoneInfo("Europe/Berlin")
PASSAGE_GRACE_SECONDS = 30


def _midnight_epoch(day: date) -> float:
    """UTC epoch of local midnight for a GTFS service date."""
    return datetime(day.year, day.month, day.day, tzinfo=BERLIN).timestamp()


def service_dates(now: datetime) -> list[date]:
    """Service dates that can produce passages in the configured window."""
    local_today = now.astimezone(BERLIN).date()
    return [local_today - timedelta(days=1), local_today, local_today + timedelta(days=1)]


def compute_passages(
    conn: sqlite3.Connection,
    now: datetime,
    horizon_minutes: int,
    categories: set[str],
    rt_feed: RtFeed | None,
    calendar: CalendarData | None = None,
    past_minutes: float = 0.0,
) -> list[Passage]:
    """Return all non-cancelled passages in the upcoming window.

    Trains whose estimated passage lies between ``now - past_minutes`` and
    ``now - PASSAGE_GRACE_SECONDS`` are included with ``passed=True`` so the
    coordinator can show them in the "recently passed" list. ``past_minutes=0``
    keeps the classic grace-only behaviour.
    """
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now_epoch = now.timestamp()
    horizon_epoch = now_epoch + horizon_minutes * 60
    upcoming_epoch = now_epoch - PASSAGE_GRACE_SECONDS
    lower_epoch = upcoming_epoch - max(0.0, float(past_minutes) * 60.0)
    if calendar is None:
        calendar = load_calendar(conn)
    passages: list[Passage] = []
    rt_trips = rt_feed.trips if rt_feed is not None else {}
    for day in service_dates(now):
        active_services = calendar.active_services(day)
        trips = load_trips_for_services(conn, active_services)
        midnight = _midnight_epoch(day)
        for trip in trips.values():
            if trip.category_group not in categories:
                continue
            rt_trip = rt_trips.get(trip.trip_id)
            delay, cancelled, realtime, estimated_secs = crossing_estimate(
                trip, rt_trip, midnight
            )
            if cancelled:
                continue
            planned_epoch = midnight + trip.pass_secs
            estimated_epoch = midnight + estimated_secs
            if estimated_epoch < lower_epoch:
                continue
            if estimated_epoch > horizon_epoch:
                continue
            planned = datetime.fromtimestamp(planned_epoch, tz=UTC)
            estimated = datetime.fromtimestamp(estimated_epoch, tz=UTC)
            data_source = "schedule"
            if realtime and rt_feed is not None:
                data_source = rt_feed.sources.get(trip.trip_id, "gtfs-rt")
            passages.append(
                Passage(
                    trip_key=trip.trip_key,
                    feed=trip.feed,
                    trip_id=trip.trip_id,
                    service_date=day,
                    line=trip.line,
                    category=trip.category,
                    category_group=trip.category_group,
                    operator=trip.operator,
                    origin=trip.origin,
                    destination=trip.destination,
                    bearing=trip.crossing.bearing,
                    direction=compass_direction(trip.crossing.bearing),
                    planned=planned,
                    estimated=estimated,
                    delay_seconds=int(delay),
                    cancelled=cancelled,
                    realtime=realtime and rt_feed is not None,
                    data_source=data_source,
                    trip=trip,
                    passed=estimated_epoch < upcoming_epoch,
                )
            )
    passages.sort(key=lambda p: (p.estimated, p.line, p.trip_key))
    return passages


def compute_map_position(
    passage: Passage,
    shape: ShapeRecord,
    now: datetime,
    *,
    point_lat: float,
    point_lon: float,
    map_radius_km: float,
    rt_feed: RtFeed | None = None,
) -> TrainPosition | None:
    """Interpolate the current position of an upcoming train on its shape."""
    trip = passage.trip
    if len(trip.stops) < 2:
        return None
    midnight = _midnight_epoch(passage.service_date)
    rt_trip = (
        rt_feed.trips.get(trip.trip_id) if rt_feed is not None else None
    )
    effective = effective_stop_times(trip, rt_trip, midnight)
    now_epoch = now.timestamp()
    now_secs = now_epoch - midnight

    first = trip.stops[0]
    last = trip.stops[-1]
    physically_passed = now_epoch > passage.estimated.timestamp()
    if now_secs < effective[0][1]:
        # Show trains that are about to leave their origin for a short while.
        if effective[0][1] - now_secs > 300:
            return None
        start_pos = shape_position(shape.points, first.dist)
        if start_pos is not None:
            lat, lon, bearing = start_pos
        else:
            lat, lon, bearing = first.lat, first.lon, trip.crossing.bearing
        status = "boarding"
        next_stop = first.name
        distance_km = haversine_m(point_lat, point_lon, lat, lon) / 1000.0
        if distance_km > map_radius_km:
            return None
        return TrainPosition(
            entity_key=f"{trip.trip_key}:{passage.service_date.isoformat()}",
            passage=passage,
            latitude=lat,
            longitude=lon,
            bearing=bearing,
            distance_to_point_km=distance_km,
            next_stop=next_stop,
            status=status,
            passed=physically_passed,
        )
    if now_secs > effective[-1][0]:
        return None

    found_lat: float | None = None
    found_lon: float | None = None
    found_bearing: float | None = None
    found_dist: float | None = None
    next_stop_name = last.name
    status = "en_route"

    for idx in range(len(trip.stops) - 1):
        cur = trip.stops[idx]
        nxt = trip.stops[idx + 1]
        arr_cur, dep_cur = effective[idx]
        arr_nxt, _dep_nxt = effective[idx + 1]
        # Dwelling at the current stop.
        if arr_cur <= now_secs <= dep_cur and dep_cur > arr_cur:
            found_lat, found_lon = cur.lat, cur.lon
            found_dist = cur.dist
            next_stop_name = nxt.name
            status = "at_stop"
            break
        if dep_cur <= now_secs <= arr_nxt:
            span = arr_nxt - dep_cur
            frac = 0.0 if span <= 0 else max(0.0, min(1.0, (now_secs - dep_cur) / span))
            dist = cur.dist + frac * (nxt.dist - cur.dist)
            pos = shape_position(shape.points, dist)
            if pos is None:
                return None
            found_lat, found_lon, found_bearing = pos
            found_dist = dist
            next_stop_name = nxt.name
            status = "approaching" if passage.estimated.timestamp() - now_epoch <= 300 else "en_route"
            break
    if found_lat is None or found_lon is None:
        return None
    final_lat, final_lon, final_bearing = found_lat, found_lon, found_bearing
    if final_bearing is None:
        # Use the shape tangent at the current stop, not at the first stop.
        pos = shape_position(
            shape.points, found_dist if found_dist is not None else first.dist
        )
        final_bearing = pos[2] if pos is not None else passage.bearing
    distance_km = haversine_m(point_lat, point_lon, final_lat, final_lon) / 1000.0
    if distance_km > map_radius_km:
        return None
    return TrainPosition(
        entity_key=f"{trip.trip_key}:{passage.service_date.isoformat()}",
        passage=passage,
        latitude=final_lat,
        longitude=final_lon,
        bearing=final_bearing,
        distance_to_point_km=distance_km,
        next_stop=next_stop_name,
        status="passed" if physically_passed else status,
        passed=physically_passed,
    )


def compute_positions(
    conn: sqlite3.Connection | None,
    passages: Iterable[Passage],
    now: datetime,
    *,
    point_lat: float,
    point_lon: float,
    map_radius_km: float,
    max_trains: int,
    rt_feed: RtFeed | None = None,
    shape_cache: dict[str, ShapeRecord | None] | None = None,
) -> list[TrainPosition]:
    """Compute positions for upcoming and recently passed trains.

    Upcoming trains are listed first; passed trains follow in chronological
    order so they never displace an upcoming train when ``max_trains`` is
    reached.
    """
    if map_radius_km <= 0 or max_trains <= 0:
        return []
    positions: list[TrainPosition] = []
    # ``shape_cache`` can be shared across calls: the map ticker passes the
    # coordinator's cache so shapes survive between data refreshes and only
    # newly needed shapes are read from SQLite.
    cache: dict[str, ShapeRecord | None] = (
        shape_cache if shape_cache is not None else {}
    )
    for passage in passages:
        shape_id = passage.trip.shape_id
        if shape_id not in cache:
            if conn is None:
                # Without a database connection (map tick fast path) an
                # unknown shape cannot be loaded; skip it without poisoning
                # the shared cache.
                continue
            row = conn.execute(
                "SELECT data FROM shapes WHERE shape_id = ?", (shape_id,)
            ).fetchone()
            if row is None:
                cache[shape_id] = None
            else:
                data = json.loads(row[0])
                c = data["crossing"]
                cache[shape_id] = ShapeRecord(
                    shape_id=shape_id,
                    points=tuple(
                        (float(p[0]), float(p[1]), float(p[2]))
                        for p in data["points"]
                    ),
                    crossing=Crossing(
                        dist=c["dist"],
                        lat=c["lat"],
                        lon=c["lon"],
                        bearing=c["bearing"],
                    ),
                )
        shape = cache[shape_id]
        if shape is None:
            continue
        position = compute_map_position(
            passage,
            shape,
            now,
            point_lat=point_lat,
            point_lon=point_lon,
            map_radius_km=map_radius_km,
            rt_feed=rt_feed,
        )
        if position is not None:
            positions.append(position)
    positions.sort(
        key=lambda p: (p.passed, p.passage.estimated, p.entity_key)
    )
    return positions[:max_trains]
