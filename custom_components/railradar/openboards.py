"""DB OpenBoards client and adapter for RailRadar.

OpenBoards is DB InfraGO's realtime departure/arrival board API in the DB API
Marketplace (free tier: 10 requests/s). This module turns station boards into
the same :class:`~.models.RtFeed` used by the GTFS-RT path.

Pipeline
--------
``plan_openboards_queries``
    Reads upcoming trips from the point index. For each trip it resolves the
    stop before the crossing (departure board) and the stop after the crossing
    (arrival board) to EVA numbers via the OpenStation directory. Only these
    two actual stops of the train are queried - a train passing the bridge
    without stopping is still covered through its own neighbouring stops.
    At most 60 stations are queried; if there are more, those covering the
    most trains win.

``OpenBoardsClient.async_fetch_boards``
    POSTs ``/departures`` and/or ``/arrivals`` per station with a time window
    around the current look-ahead, 0 via stops and max. 50 entries per product
    class. Requests run with at most 5 concurrent calls. Authentication errors
    (HTTP 401/403) abort immediately; single-station errors are skipped, and
    an all-station failure raises :class:`OpenBoardsError`.

``build_feed_from_boards``
    Matches board entries to planned stop events by normalised line name and
    scheduled time (tolerance ±4 minutes). The difference between ``time``
    and ``timeSchedule`` becomes the delay. Cancellation handling is
    conservative: only when both anchor stops are cancelled is the whole trip
    marked cancelled; a single cancelled stop is treated as skipped and a
    neutral helper update is added if necessary.

``merge_feeds``
    Hybrid merge: GTFS-RT is the base, OpenBoards overlays matched trips.
    GTFS-RT trip cancellations are kept, OpenBoards cancellations of matched
    trips win, and neutral OpenBoards helper updates never erase real
    GTFS-RT delays. Per-trip source labels are preserved for entity attributes.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp

from .const import OPENBOARDS_BASE_URL, VERSION
from .gtfs_rt import is_trip_cancelled
from .gtfs_static import load_calendar, load_trips_for_services
from .models import RtFeed, RtStopUpdate, RtTripUpdate
from .openstation import StationDirectory

_LOGGER = logging.getLogger(__name__)

BERLIN = ZoneInfo("Europe/Berlin")
MATCH_TOLERANCE_SECONDS = 240
PLAN_GRACE_BEFORE_SECONDS = 900
PLAN_EXTRA_AFTER_SECONDS = 1800
DEFAULT_MAX_STATIONS = 60
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=30, sock_read=25)
TRIP_CANCELED = 3
STOP_SCHEDULED = 0
STOP_SKIPPED = 1

KIND_DEPARTURES = "departures"
KIND_ARRIVALS = "arrivals"


class OpenBoardsError(Exception):
    """Base error for OpenBoards requests."""


class OpenBoardsAuthError(OpenBoardsError):
    """The API key or client ID was rejected."""


def normalize_line(line: str) -> str:
    """Normalise a line name for matching ('S 1' == 'S1', 'RE 1' == 'RE1')."""
    return re.sub(r"[^A-Z0-9]", "", (line or "").upper())


def _midnight_epoch(day: date) -> float:
    return datetime(day.year, day.month, day.day, tzinfo=BERLIN).timestamp()


def _service_dates(now: datetime) -> list[date]:
    today = now.astimezone(BERLIN).date()
    return [today - timedelta(days=1), today, today + timedelta(days=1)]


def _parse_iso(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BERLIN)
    return parsed.timestamp()


def _board_line(entry: dict[str, Any]) -> str:
    transport = entry.get("transport") or {}
    line = transport.get("line") or {}
    name = line.get("name") if isinstance(line, dict) else None
    if name:
        return str(name)
    return str(transport.get("journeyDescription") or "")


@dataclass(frozen=True, slots=True)
class AnchorExpectation:
    """One scheduled stop event that should appear on a station board."""

    trip_key: str
    trip_id: str
    stop_seq: int
    line: str
    planned_epoch: float
    kind: str


@dataclass(slots=True)
class StationPlan:
    """Board expectations grouped by EVA and board type."""

    eva: str
    departures: list[AnchorExpectation] = field(default_factory=list)
    arrivals: list[AnchorExpectation] = field(default_factory=list)


@dataclass(slots=True)
class OpenBoardsPlan:
    """All station queries for one refresh."""

    stations: dict[str, StationPlan] = field(default_factory=dict)
    # trip_key -> (previous anchor stop sequence, next anchor stop sequence)
    trip_anchors: dict[str, tuple[int, int]] = field(default_factory=dict)
    # trip_key -> raw GTFS trip_id (needed for the unified RtFeed model)
    trip_ids: dict[str, str] = field(default_factory=dict)
    skipped_stops: int = 0

    @property
    def request_count(self) -> int:
        """Number of HTTP board requests required."""
        return sum(
            (1 if station.departures else 0) + (1 if station.arrivals else 0)
            for station in self.stations.values()
        )


def plan_openboards_queries(
    index_path: Path,
    now: datetime,
    horizon_minutes: int,
    categories: set[str],
    directory: StationDirectory,
    *,
    max_stations: int = DEFAULT_MAX_STATIONS,
) -> OpenBoardsPlan:
    """Select anchor stations and expected board entries for upcoming trips."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now_epoch = now.timestamp()
    start_epoch = now_epoch - PLAN_GRACE_BEFORE_SECONDS
    end_epoch = now_epoch + horizon_minutes * 60 + PLAN_EXTRA_AFTER_SECONDS
    plan = OpenBoardsPlan()
    conn = sqlite3.connect(f"file:{index_path}?mode=ro", uri=True)
    try:
        calendar = load_calendar(conn)
        for day in _service_dates(now):
            active = calendar.active_services(day)
            trips = load_trips_for_services(conn, active)
            midnight = _midnight_epoch(day)
            for trip in trips.values():
                if trip.category_group not in categories:
                    continue
                planned_epoch = midnight + trip.pass_secs
                if planned_epoch < start_epoch or planned_epoch > end_epoch:
                    continue
                prev_stop = next((s for s in trip.stops if s.seq == trip.prev_seq), None)
                next_stop = next((s for s in trip.stops if s.seq == trip.next_seq), None)
                if prev_stop is None or next_stop is None:
                    continue
                prev_eva = directory.resolve(prev_stop.name)
                next_eva = directory.resolve(next_stop.name)
                if prev_eva is None or next_eva is None:
                    plan.skipped_stops += 1
                    continue
                for stop, eva, kind in (
                    (prev_stop, prev_eva, KIND_DEPARTURES),
                    (next_stop, next_eva, KIND_ARRIVALS),
                ):
                    station = plan.stations.setdefault(eva, StationPlan(eva=eva))
                    expectation = AnchorExpectation(
                        trip_key=trip.trip_key,
                        trip_id=trip.trip_id,
                        stop_seq=stop.seq,
                        line=trip.line,
                        planned_epoch=midnight + (stop.dep_secs if kind == KIND_DEPARTURES else stop.arr_secs),
                        kind=kind,
                    )
                    if kind == KIND_DEPARTURES:
                        station.departures.append(expectation)
                    else:
                        station.arrivals.append(expectation)
                plan.trip_anchors[trip.trip_key] = (prev_stop.seq, next_stop.seq)
                plan.trip_ids[trip.trip_key] = trip.trip_id
    finally:
        conn.close()

    if len(plan.stations) > max_stations:
        # Keep the stations that cover the most anchor expectations.
        ordered = sorted(
            plan.stations.values(),
            key=lambda s: (-(len(s.departures) + len(s.arrivals)), s.eva),
        )[:max_stations]
        kept = {station.eva: station for station in ordered}
        plan.stations = kept
        kept_trips = {
            exp.trip_key
            for station in kept.values()
            for exp in (*station.departures, *station.arrivals)
        }
        plan.trip_anchors = {
            key: value for key, value in plan.trip_anchors.items() if key in kept_trips
        }
        plan.trip_ids = {
            key: value for key, value in plan.trip_ids.items() if key in kept_trips
        }
    return plan


def _match_entries(
    expectations: list[AnchorExpectation],
    entries: list[dict[str, Any]],
) -> dict[str, tuple[float, bool]]:
    """Match expectations to board entries. Returns trip_key -> (delay, cancelled)."""
    parsed: list[tuple[float, float, dict[str, Any], set[str]]] = []
    for entry in entries:
        line = _board_line(entry)
        planned = _parse_iso(entry.get("timeSchedule")) or _parse_iso(entry.get("time"))
        actual = _parse_iso(entry.get("time")) or planned
        if planned is None or actual is None:
            continue
        transport = entry.get("transport") or {}
        category = normalize_line(str(transport.get("category") or ""))
        number = str(transport.get("journeyNumber") or "")
        candidates = {normalize_line(line)}
        if category and number:
            candidates.add(normalize_line(f"{category}{number}"))
        candidates.discard("")
        parsed.append((planned, actual, entry, candidates))

    matched: dict[str, tuple[float, bool]] = {}
    for exp in expectations:
        wanted = normalize_line(exp.line)
        best: tuple[float, float, bool] | None = None  # (time diff, delay, cancelled)
        for planned, actual, entry, candidates in parsed:
            if wanted not in candidates:
                continue
            diff = abs(planned - exp.planned_epoch)
            if diff > MATCH_TOLERANCE_SECONDS:
                continue
            if best is None or diff < best[0]:
                delay = actual - planned
                best = (diff, delay, bool(entry.get("cancelled")))
        if best is not None:
            matched[exp.trip_key] = (best[1], best[2])
    return matched


def build_feed_from_boards(
    now: datetime,
    plan: OpenBoardsPlan,
    boards: dict[str, tuple[list[dict[str, Any]] | None, list[dict[str, Any]] | None]],
) -> RtFeed:
    """Convert station boards into the unified realtime feed model."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now_epoch = now.timestamp()
    # trip_key -> stop_seq -> (delay, cancelled, kind)
    updates: dict[str, dict[int, tuple[float, bool, str]]] = {}
    for eva, station in plan.stations.items():
        departures, arrivals = boards.get(eva, (None, None))
        for expectations, entries, kind in (
            (station.departures, departures, KIND_DEPARTURES),
            (station.arrivals, arrivals, KIND_ARRIVALS),
        ):
            if not expectations or not entries:
                continue
            matched = _match_entries(expectations, entries)
            seq_by_trip = {exp.trip_key: exp.stop_seq for exp in expectations}
            for trip_key, (delay, cancelled) in matched.items():
                seq = seq_by_trip[trip_key]
                updates.setdefault(trip_key, {})[seq] = (delay, cancelled, kind)

    trips: dict[str, RtTripUpdate] = {}
    entity_count = 0
    for trip_key, stop_updates in updates.items():
        anchors = plan.trip_anchors.get(trip_key)
        trip_id = plan.trip_ids.get(trip_key)
        if anchors is None or trip_id is None:
            continue
        anchor_seqs = set(anchors)
        matched_seqs = set(stop_updates)
        canceled_seqs = {seq for seq, value in stop_updates.items() if value[1]}
        trip_canceled = (
            len(anchor_seqs) >= 2
            and matched_seqs >= anchor_seqs
            and canceled_seqs >= anchor_seqs
        )
        rt_updates: list[RtStopUpdate] = []
        for seq, (delay, cancelled, kind) in sorted(stop_updates.items()):
            # A single cancelled board entry is not enough to declare the
            # whole trip cancelled: keep the other anchor as a running stop so
            # the shared trip-cancellation helper does not overreact.
            effective_canceled = cancelled and trip_canceled
            rt_updates.append(
                RtStopUpdate(
                    stop_sequence=seq,
                    stop_id=None,
                    arrival_delay=(
                        None if effective_canceled else (int(round(delay)) if kind == KIND_ARRIVALS else None)
                    ),
                    departure_delay=(
                        None if effective_canceled else (int(round(delay)) if kind == KIND_DEPARTURES else None)
                    ),
                    arrival_time=None,
                    departure_time=None,
                    schedule_relationship=STOP_SKIPPED if effective_canceled else STOP_SCHEDULED,
                )
            )
        # If one anchor reported a cancellation but the trip is not cancelled,
        # add a neutral update for the other anchor if it was not matched.
        if canceled_seqs and not trip_canceled:
            for seq in anchor_seqs - matched_seqs:
                rt_updates.append(
                    RtStopUpdate(
                        stop_sequence=seq,
                        stop_id=None,
                        arrival_delay=None,
                        departure_delay=None,
                        arrival_time=None,
                        departure_time=None,
                        schedule_relationship=STOP_SCHEDULED,
                    )
                )
        trips[trip_id] = RtTripUpdate(
            trip_id=trip_id,
            route_id=None,
            start_date=None,
            start_time=None,
            schedule_relationship=TRIP_CANCELED if trip_canceled else 0,
            trip_delay=None,
            timestamp=int(now_epoch),
            stop_updates=tuple(rt_updates),
        )
        entity_count += len(rt_updates)
    return RtFeed(
        timestamp=int(now_epoch),
        trips=trips,
        entity_count=entity_count,
        sources={refresh.trip_id: "openboards" for refresh in trips.values()},
    )


def merge_feeds(
    now: datetime,
    openboards_feed: RtFeed | None,
    gtfs_feed: RtFeed | None,
) -> RtFeed | None:
    """Merge OpenBoards and GTFS-RT: OpenBoards wins for matched trips.

    GTFS-RT remains the base for every trip it knows (including cancellations
    which OpenBoards did not report) and fills all trips OpenBoards could not
    match. If only one feed is available it is returned unchanged.
    """
    if openboards_feed is None:
        return gtfs_feed
    if gtfs_feed is None:
        return openboards_feed
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    timestamp = int(now.timestamp())
    merged: dict[str, RtTripUpdate] = dict(gtfs_feed.trips)
    sources: dict[str, str] = {
        trip_id: gtfs_feed.sources.get(trip_id, "gtfs-rt")
        for trip_id in gtfs_feed.trips
    }
    for raw_trip_id, ob_trip in openboards_feed.trips.items():
        gtfs_trip = gtfs_feed.trips.get(raw_trip_id)
        if gtfs_trip is None:
            merged[raw_trip_id] = ob_trip
            sources[raw_trip_id] = "openboards"
            continue
        sources[raw_trip_id] = "gtfs-rt+openboards"
        if gtfs_trip.schedule_relationship == TRIP_CANCELED:
            # A GTFS-RT trip cancellation is a strong signal; keep it.
            continue
        by_seq: dict[int, RtStopUpdate] = {}
        extras: list[RtStopUpdate] = []
        for update in gtfs_trip.stop_updates:
            if update.stop_sequence is None:
                extras.append(update)
            else:
                by_seq[update.stop_sequence] = update
        for update in ob_trip.stop_updates:
            if update.stop_sequence is None:
                extras.append(update)
                continue
            has_delay = (
                update.arrival_delay is not None or update.departure_delay is not None
            )
            # OpenBoards sometimes adds a neutral helper update for the other
            # anchor when only one stop was cancelled. Do not let such a helper
            # erase a real GTFS-RT delay for that stop.
            if (
                update.schedule_relationship == STOP_SCHEDULED
                and not has_delay
                and update.stop_sequence in by_seq
            ):
                continue
            by_seq[update.stop_sequence] = update
        if ob_trip.schedule_relationship == TRIP_CANCELED or is_trip_cancelled(ob_trip):
            schedule_relationship = TRIP_CANCELED
            stop_updates = ob_trip.stop_updates
        else:
            schedule_relationship = 0
            stop_updates = tuple(
                sorted(by_seq.values(), key=lambda u: u.stop_sequence or -1)
            ) + tuple(extras)
        merged[raw_trip_id] = RtTripUpdate(
            trip_id=raw_trip_id,
            route_id=gtfs_trip.route_id or ob_trip.route_id,
            start_date=gtfs_trip.start_date or ob_trip.start_date,
            start_time=gtfs_trip.start_time or ob_trip.start_time,
            schedule_relationship=schedule_relationship,
            trip_delay=(
                ob_trip.trip_delay
                if ob_trip.trip_delay is not None
                else gtfs_trip.trip_delay
            ),
            timestamp=max(gtfs_trip.timestamp or 0, ob_trip.timestamp or 0) or timestamp,
            stop_updates=stop_updates,
        )
    return RtFeed(
        timestamp=timestamp,
        trips=merged,
        entity_count=gtfs_feed.entity_count + openboards_feed.entity_count,
        sources=sources,
    )


class OpenBoardsClient:
    """Async HTTP client for the DB API Marketplace OpenBoards endpoints."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_key: str,
        client_id: str,
        *,
        base_url: str = OPENBOARDS_BASE_URL,
    ) -> None:
        """Initialise the client with Home Assistant's shared web session."""
        self._session = session
        self._headers = {
            "DB-Api-Key": api_key,
            "DB-Client-Id": client_id,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"RailRadar/{VERSION} (Home Assistant custom integration)",
        }
        self._base_url = base_url.rstrip("/")

    async def _async_request(
        self, endpoint: str, payload: dict[str, Any]
    ) -> list[dict[str, Any]]:
        url = f"{self._base_url}/{endpoint}"
        try:
            async with self._session.post(
                url, json=payload, headers=self._headers, timeout=HTTP_TIMEOUT
            ) as resp:
                if resp.status in (401, 403):
                    raise OpenBoardsAuthError(
                        f"OpenBoards rejected the credentials (HTTP {resp.status})"
                    )
                if resp.status == 429:
                    raise OpenBoardsError("OpenBoards rate limit reached (HTTP 429)")
                if resp.status >= 400:
                    raise OpenBoardsError(f"OpenBoards returned HTTP {resp.status}")
                data = await resp.json(content_type=None)
        except OpenBoardsError:
            raise
        except (aiohttp.ClientError, TimeoutError, OSError, ValueError) as err:
            raise OpenBoardsError(f"OpenBoards request failed: {err}") from err
        if not isinstance(data, dict):
            raise OpenBoardsError("OpenBoards returned an unexpected payload")
        entries = data.get(endpoint)
        if not isinstance(entries, list):
            return []
        return [entry for entry in entries if isinstance(entry, dict)]

    async def async_fetch_boards(
        self,
        plan: OpenBoardsPlan,
        time_start: datetime,
        time_end: datetime,
        *,
        max_concurrency: int = 5,
    ) -> dict[str, tuple[list[dict[str, Any]] | None, list[dict[str, Any]] | None]]:
        """Fetch departure and/or arrival boards for all planned stations."""
        semaphore = asyncio.Semaphore(max(1, max_concurrency))
        time_start_iso = time_start.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        time_end_iso = time_end.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")

        async def _fetch_one(endpoint: str, eva: str) -> list[dict[str, Any]]:
            async with semaphore:
                return await self._async_request(
                    endpoint,
                    {
                        "stopPlaceOrStation": {"evaNumbers": [eva]},
                        "timeWindow": {"timeStart": time_start_iso, "timeEnd": time_end_iso},
                        "maxViaStops": 0,
                        "maxEntriesPerTransportType": 50,
                        "languages": ["deu"],
                    },
                )

        async def _fetch_station(station: StationPlan) -> tuple[str, tuple[list[dict[str, Any]] | None, list[dict[str, Any]] | None]]:
            dep = await _fetch_one(KIND_DEPARTURES, station.eva) if station.departures else None
            arr = await _fetch_one(KIND_ARRIVALS, station.eva) if station.arrivals else None
            return station.eva, (dep, arr)

        results = await asyncio.gather(
            *(_fetch_station(station) for station in plan.stations.values()),
            return_exceptions=True,
        )
        boards: dict[str, tuple[list[dict[str, Any]] | None, list[dict[str, Any]] | None]] = {}
        first_error: BaseException | None = None
        for result in results:
            if isinstance(result, OpenBoardsAuthError):
                raise result
            if isinstance(result, BaseException):
                _LOGGER.debug("OpenBoards board request failed: %s", result)
                if first_error is None:
                    first_error = result
                continue
            eva, board = result
            boards[eva] = board
        if not boards and first_error is not None:
            if isinstance(first_error, OpenBoardsError):
                raise first_error
            raise OpenBoardsError(str(first_error)) from first_error
        return boards
