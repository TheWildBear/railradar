"""Typed data models used by RailRadar.

The models separate four concerns:

* Static timetable: :class:`Crossing`, :class:`StopTime`, :class:`ShapeRecord`,
  :class:`TripRecord`, :class:`CalendarData`.
* Realtime input: :class:`RtFeed`, :class:`RtTripUpdate`,
  :class:`RtStopUpdate`. OpenBoards and GTFS-RT are both converted into this
  common shape so downstream code has a single code path.
* Computed result: :class:`Passage` (one train at the point) and
  :class:`TrainPosition` (interpolated map marker).
* Coordinator output: :class:`PointData`, consumed by all entities.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from .geo import ShapePoint


@dataclass(frozen=True, slots=True)
class Crossing:
    """Where and when a shape passes the configured point."""

    dist: float
    lat: float
    lon: float
    bearing: float


@dataclass(frozen=True, slots=True)
class StopTime:
    """A scheduled stop of a trip."""

    seq: int
    stop_id: str
    name: str
    lat: float
    lon: float
    arr_secs: float
    dep_secs: float
    dist: float
    pickup: int = 0
    drop_off: int = 0


@dataclass(frozen=True, slots=True)
class ShapeRecord:
    """A route geometry that crosses the configured point."""

    shape_id: str
    points: tuple[ShapePoint, ...]
    crossing: Crossing


@dataclass(frozen=True, slots=True)
class TripRecord:
    """A scheduled trip whose route passes the configured point."""

    trip_key: str
    feed: str
    trip_id: str
    service_key: str
    shape_id: str
    line: str
    category: str
    category_group: str
    operator: str
    route_type: int
    crossing: Crossing
    pass_secs: float
    prev_seq: int
    next_seq: int
    prev_dep_secs: float
    next_arr_secs: float
    origin: str
    destination: str
    stops: tuple[StopTime, ...]

    @property
    def planned_offset(self) -> float:
        """Fraction of the way from the previous departure to the next arrival."""
        span = self.next_arr_secs - self.prev_dep_secs
        if span <= 0:
            return 0.0
        return max(0.0, min(1.0, (self.pass_secs - self.prev_dep_secs) / span))


@dataclass(frozen=True, slots=True)
class CalendarRule:
    """Regular weekly service pattern."""

    service_key: str
    weekdays: int  # bit 0 = Monday ... bit 6 = Sunday
    start_date: date
    end_date: date


@dataclass(slots=True)
class CalendarData:
    """Service calendar plus exception dates."""

    rules: dict[str, CalendarRule] = field(default_factory=dict)
    exceptions: dict[str, dict[date, int]] = field(default_factory=dict)

    def is_active(self, service_key: str, day: date) -> bool:
        """Return whether a service runs on a local service date."""
        exception = self.exceptions.get(service_key, {}).get(day)
        if exception == 1:
            return True
        if exception == 2:
            return False
        rule = self.rules.get(service_key)
        if rule is None:
            return False
        return (
            rule.start_date <= day <= rule.end_date
            and bool(rule.weekdays & (1 << day.weekday()))
        )

    def active_services(self, day: date) -> set[str]:
        """Return all service keys active on a local service date."""
        active: set[str] = set()
        for key in set(self.rules) | set(self.exceptions):
            if self.is_active(key, day):
                active.add(key)
        return active


@dataclass(frozen=True, slots=True)
class RtStopUpdate:
    """Realtime update for one stop of a trip."""

    stop_sequence: int | None
    stop_id: str | None
    arrival_delay: int | None
    departure_delay: int | None
    arrival_time: int | None
    departure_time: int | None
    schedule_relationship: int


@dataclass(frozen=True, slots=True)
class RtTripUpdate:
    """Realtime update for one trip."""

    trip_id: str
    route_id: str | None
    start_date: str | None
    start_time: str | None
    schedule_relationship: int
    trip_delay: int | None
    timestamp: int | None
    stop_updates: tuple[RtStopUpdate, ...]


@dataclass(frozen=True, slots=True)
class RtFeed:
    """Parsed GTFS-Realtime feed."""

    timestamp: int | None
    trips: dict[str, RtTripUpdate]
    entity_count: int
    # Optional per-trip source labels ("openboards", "gtfs-rt",
    # "gtfs-rt+openboards"); an empty map means plain GTFS-RT.
    sources: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Passage:
    """One computed passage at the configured point."""

    trip_key: str
    feed: str
    trip_id: str
    service_date: date
    line: str
    category: str
    category_group: str
    operator: str
    origin: str
    destination: str
    bearing: float
    direction: str
    planned: datetime
    estimated: datetime
    delay_seconds: int
    cancelled: bool
    realtime: bool
    data_source: str
    trip: TripRecord
    stop_delays: tuple[int, ...] = ()
    # True while the train is kept in the "recently passed" window after its
    # estimated passage; such trains are not "upcoming" anymore.
    passed: bool = False

    def as_dict(self) -> dict[str, Any]:
        """Return a compact, JSON-serialisable representation."""
        return {
            "trip_id": self.trip_key,
            "line": self.line,
            "category": self.category,
            "category_group": self.category_group,
            "operator": self.operator,
            "origin": self.origin,
            "destination": self.destination,
            "direction": self.direction,
            "bearing": round(self.bearing, 1),
            "planned": self.planned.isoformat(),
            "estimated": self.estimated.isoformat(),
            "delay_seconds": self.delay_seconds,
            "cancelled": self.cancelled,
            "realtime": self.realtime,
            "data_source": self.data_source,
            "passed": self.passed,
        }


@dataclass(frozen=True, slots=True)
class TrainPosition:
    """Current position of an upcoming train on the map."""

    entity_key: str
    passage: Passage
    latitude: float
    longitude: float
    bearing: float
    distance_to_point_km: float
    next_stop: str
    status: str
    # True once the train's estimated passage time is in the past. Such a
    # train keeps its marker for map_passed_minutes while it is still on its
    # route inside the map radius.
    passed: bool = False

    def as_attributes(self) -> dict[str, Any]:
        """Return map-marker attributes."""
        attrs = self.passage.as_dict()
        attrs.update(
            {
                "latitude": self.latitude,
                "longitude": self.longitude,
                "gps": False,
                "position_source": "schedule+realtime",
                "bearing": round(self.bearing, 1),
                "direction": self.passage.direction,
                "distance_to_point_km": round(self.distance_to_point_km, 2),
                "next_stop": self.next_stop,
                "train_status": self.status,
                "passed": self.passed,
            }
        )
        return attrs


@dataclass(frozen=True, slots=True)
class IndexMeta:
    """Metadata stored alongside a point index."""

    built_at: float
    latitude: float
    longitude: float
    radius: float
    feed_version: str
    feed_checked_at: float
    trip_count: int
    shape_count: int
    source: str = "DELFI / gtfs.de"


@dataclass(slots=True)
class PointData:
    """Coordinator result consumed by all entities."""

    upcoming: list[Passage]
    next_train: Passage | None
    map_trains: list[TrainPosition]
    newly_passed: list[Passage]
    index_meta: IndexMeta
    rt_ok: bool
    rt_timestamp: int | None
    rt_error: str | None
    updated_at: datetime
    rt_source: str = "gtfs-rt"
    recently_passed: list[Passage] = field(default_factory=list)
    openboards_matched: int = 0
    gtfs_fill_matched: int = 0
    gtfs_fill_age_seconds: int | None = None
