"""Data update coordinator for RailRadar.

Refresh pipeline (one coordinator update)
-----------------------------------------
1. ``FeedManager.async_ensure_index`` returns the point Index, rebuilding it
   when the configured refresh interval elapsed or coordinates changed. If a
   rebuild fails, an existing index keeps working (``UpdateFailed`` only when
   there is no index at all).
2. ``_async_fetch_live`` picks live data according to ``live_mode``:

   * ``hybrid``: fetch OpenBoards every refresh; fetch GTFS-RT only when its
     own (configurable, default 180 s) interval elapsed and merge both.
   * ``auto``: OpenBoards if credentials exist, otherwise/on failure GTFS-RT.
   * ``openboards``: OpenBoards only.
   * ``gtfs_rt``: free feed only.

3. ``compute_from_index`` runs in an executor thread: it reads calendar,
   trips, stops and shapes from SQLite, computes passages and interpolates
   map positions.
4. Counts per source are derived for the data-status/diagnostics sensors and
   the passage event fires for every train whose estimated time lies between
   the previous and current update.

All blocking work is pushed to executor threads; only the aiohttp calls run
on the event loop.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_APPROACHING_LEAD_MINUTES,
    CONF_CATEGORIES,
    CONF_GTFS_FILL_INTERVAL_SECONDS,
    CONF_HORIZON_MINUTES,
    CONF_LATITUDE,
    CONF_LIST_SIZE,
    CONF_LIVE_MODE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_MAP_PASSED_MINUTES,
    CONF_MAP_RADIUS_KM,
    CONF_MAP_UPDATE_SECONDS,
    CONF_MAX_MAP_TRAINS,
    CONF_OPENBOARDS_API_KEY,
    CONF_OPENBOARDS_CLIENT_ID,
    CONF_OPENBOARDS_FALLBACK,
    CONF_RADIUS,
    CONF_RECENTLY_PASSED_MINUTES,
    CONF_STATIC_REFRESH_DAYS,
    CONF_UPDATE_INTERVAL_SECONDS,
    DEFAULT_APPROACHING_LEAD_MINUTES,
    DEFAULT_CATEGORIES,
    DEFAULT_GTFS_FILL_INTERVAL_SECONDS,
    DEFAULT_HORIZON_MINUTES,
    DEFAULT_LIST_SIZE,
    DEFAULT_LIVE_MODE,
    DEFAULT_MAP_PASSED_MINUTES,
    DEFAULT_MAP_RADIUS_KM,
    DEFAULT_MAP_UPDATE_SECONDS,
    DEFAULT_MAX_MAP_TRAINS,
    DEFAULT_OPENBOARDS_FALLBACK,
    DEFAULT_RECENTLY_PASSED_MINUTES,
    DEFAULT_STATIC_REFRESH_DAYS,
    DEFAULT_UPDATE_INTERVAL_SECONDS,
    DOMAIN,
    GTFS_REALTIME_URL,
    LIVE_MODE_GTFS_RT,
    LIVE_MODE_HYBRID,
    LIVE_MODE_OPENBOARDS,
    VERSION,
)
from .feed_manager import FeedManager
from .gtfs_rt import parse_feed
from .gtfs_static import load_calendar, read_meta
from .models import IndexMeta, Passage, PointData, RtFeed, ShapeRecord, TrainPosition
from .openboards import (
    OpenBoardsAuthError,
    OpenBoardsClient,
    OpenBoardsError,
    build_feed_from_boards,
    merge_feeds,
    plan_openboards_queries,
)
from .openstation import StationDirectory
from .passages import PASSAGE_GRACE_SECONDS, compute_passages, compute_positions

_LOGGER = logging.getLogger(__name__)

RT_TIMEOUT = aiohttp.ClientTimeout(total=30, sock_read=20)
RT_STALE_SECONDS = 900
OPENBOARDS_AUTH_BACKOFF_SECONDS = 300


def point_coordinates(data: dict[str, Any]) -> tuple[float, float, float]:
    """Return latitude, longitude and radius from config entry data."""
    location = data.get(CONF_LOCATION) or {}
    lat = float(data.get(CONF_LATITUDE, location.get("latitude", 0.0)))
    lon = float(data.get(CONF_LONGITUDE, location.get("longitude", 0.0)))
    radius = float(data.get(CONF_RADIUS, location.get("radius", 150.0)))
    return lat, lon, radius


def compute_from_index(
    index_path: Path,
    now: datetime,
    *,
    latitude: float,
    longitude: float,
    horizon_minutes: int,
    categories: set[str],
    map_radius_km: float,
    max_map_trains: int,
    rt_feed: RtFeed | None,
    recently_passed_minutes: float = 0.0,
    map_passed_minutes: float = 0.0,
    shape_cache: dict[str, ShapeRecord | None] | None = None,
) -> tuple[IndexMeta, list[Passage], list[TrainPosition]]:
    """Read the index and compute upcoming passages and map positions.

    Passages are computed over the larger of the two past windows. The list
    of recently passed trains uses ``recently_passed_minutes``; map markers
    keep passed trains for ``map_passed_minutes`` while they are still inside
    the map radius and not yet at their destination.
    """
    now_epoch = now.timestamp()
    map_floor = now_epoch - PASSAGE_GRACE_SECONDS - max(0.0, map_passed_minutes) * 60.0
    conn = sqlite3.connect(f"file:{index_path}?mode=ro", uri=True)
    try:
        meta = read_meta(conn)
        calendar = load_calendar(conn)
        passages = compute_passages(
            conn,
            now,
            horizon_minutes,
            categories,
            rt_feed,
            calendar,
            past_minutes=max(recently_passed_minutes, map_passed_minutes),
        )
        map_candidates = [
            passage
            for passage in passages
            if not passage.passed or passage.estimated.timestamp() >= map_floor
        ]
        positions = compute_positions(
            conn,
            map_candidates,
            now,
            point_lat=latitude,
            point_lon=longitude,
            map_radius_km=map_radius_km,
            max_trains=max_map_trains,
            rt_feed=rt_feed,
            shape_cache=shape_cache,
        )
    finally:
        conn.close()
    return meta, passages, positions


def compute_tick_positions(
    index_path: Path,
    passages: list[Passage],
    shape_cache: dict[str, ShapeRecord | None],
    now: datetime,
    *,
    latitude: float,
    longitude: float,
    map_radius_km: float,
    max_map_trains: int,
    map_passed_minutes: float,
    rt_feed: RtFeed | None,
) -> list[TrainPosition]:
    """Recompute map positions between data refreshes without any network access.

    Only local interpolation runs here: passages from the last refresh are
    filtered to the current map time window and evaluated at ``now``. Shapes
    come from the coordinator's in-memory cache; only shapes that appeared in
    the meantime are read from SQLite. No HTTP request and no full passage
    recomputation happens in a map tick.
    """
    if map_radius_km <= 0 or max_map_trains <= 0:
        return []
    floor = now.timestamp() - PASSAGE_GRACE_SECONDS - max(0.0, map_passed_minutes) * 60.0
    candidates = [
        passage for passage in passages if passage.estimated.timestamp() >= floor
    ]
    if not candidates:
        return []
    # Only shapes missing from the shared cache need SQLite. In steady state
    # every tick can run entirely from memory without opening the database.
    conn: sqlite3.Connection | None = None
    if any(p.trip.shape_id not in shape_cache for p in candidates):
        conn = sqlite3.connect(f"file:{index_path}?mode=ro", uri=True)
    try:
        return compute_positions(
            conn,
            candidates,
            now,
            point_lat=latitude,
            point_lon=longitude,
            map_radius_km=map_radius_km,
            max_trains=max_map_trains,
            rt_feed=rt_feed,
            shape_cache=shape_cache,
        )
    finally:
        if conn is not None:
            conn.close()


class RailRadarCoordinator(DataUpdateCoordinator[PointData]):
    """Coordinator that refreshes departures and map positions."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        feed_manager: FeedManager,
    ) -> None:
        """Initialise the coordinator with options from the config entry."""
        options = {**entry.options}
        interval = int(
            options.get(CONF_UPDATE_INTERVAL_SECONDS, DEFAULT_UPDATE_INTERVAL_SECONDS)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=timedelta(seconds=interval),
        )
        self.entry = entry
        self.feed_manager = feed_manager
        self.latitude, self.longitude, self.radius = point_coordinates(dict(entry.data))
        self.horizon_minutes = int(
            options.get(CONF_HORIZON_MINUTES, DEFAULT_HORIZON_MINUTES)
        )
        self.list_size = int(options.get(CONF_LIST_SIZE, DEFAULT_LIST_SIZE))
        self.map_radius_km = float(
            options.get(CONF_MAP_RADIUS_KM, DEFAULT_MAP_RADIUS_KM)
        )
        self.max_map_trains = int(
            options.get(CONF_MAX_MAP_TRAINS, DEFAULT_MAX_MAP_TRAINS)
        )
        self.approaching_lead_minutes = int(
            options.get(
                CONF_APPROACHING_LEAD_MINUTES, DEFAULT_APPROACHING_LEAD_MINUTES
            )
        )
        self.recently_passed_minutes = int(
            options.get(
                CONF_RECENTLY_PASSED_MINUTES, DEFAULT_RECENTLY_PASSED_MINUTES
            )
        )
        self.map_passed_minutes = int(
            options.get(CONF_MAP_PASSED_MINUTES, DEFAULT_MAP_PASSED_MINUTES)
        )
        self.map_update_seconds = int(
            options.get(CONF_MAP_UPDATE_SECONDS, DEFAULT_MAP_UPDATE_SECONDS)
        )
        self.categories = set(
            options.get(CONF_CATEGORIES, DEFAULT_CATEGORIES)
        )
        self.static_refresh_days = int(
            options.get(CONF_STATIC_REFRESH_DAYS, DEFAULT_STATIC_REFRESH_DAYS)
        )
        self.live_mode = str(options.get(CONF_LIVE_MODE, DEFAULT_LIVE_MODE))
        self.openboards_api_key = str(options.get(CONF_OPENBOARDS_API_KEY) or "")
        self.openboards_client_id = str(options.get(CONF_OPENBOARDS_CLIENT_ID) or "")
        self.openboards_fallback = bool(
            options.get(CONF_OPENBOARDS_FALLBACK, DEFAULT_OPENBOARDS_FALLBACK)
        )
        self.gtfs_fill_interval_seconds = int(
            options.get(
                CONF_GTFS_FILL_INTERVAL_SECONDS, DEFAULT_GTFS_FILL_INTERVAL_SECONDS
            )
        )

        self.index_path = feed_manager.index_path(entry.entry_id)
        self._rt_etag: str | None = None
        self._rt_feed: RtFeed | None = None
        self._rt_available: bool | None = None
        self._gtfs_fetched_at: datetime | None = None
        self._openboards_failure_logged = False
        self._gtfs_fill_failure_logged = False
        self._openboards_auth_failed = False
        self._openboards_backoff_until: datetime | None = None
        self._static_refresh_error: str | None = None
        self._index_missing_logged = False
        self._previous_upcoming: list[Passage] | None = None
        # Snapshot of entry.data the coordinator was built with. A change
        # means the point itself moved and the entry has to reload; pure
        # options changes are applied live via apply_options().
        self._data_snapshot = dict(entry.data)

        # Local map interpolation between data refreshes (no network I/O).
        self._map_listeners: list[Callable[[], None]] = []
        self._map_unsub: Callable[[], None] | None = None
        self._map_timer_started = False
        self._map_tick_lock = asyncio.Lock()
        self._map_passages: list[Passage] = []
        self._map_shape_cache: dict[str, ShapeRecord | None] = {}
        self._map_rt_feed: RtFeed | None = None

    def async_add_map_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Register a callback for map-position-only updates (ticks)."""
        self._map_listeners.append(listener)

        def _unsubscribe() -> None:
            if listener in self._map_listeners:
                self._map_listeners.remove(listener)

        return _unsubscribe

    def _cancel_map_timer(self) -> None:
        if self._map_unsub is not None:
            self._map_unsub()
            self._map_unsub = None

    def _reschedule_map_timer(self) -> None:
        """(Re)arm or cancel the local map tick timer from current options."""
        self._cancel_map_timer()
        if not self._map_timer_started or self.map_update_seconds <= 0:
            return
        self._map_unsub = async_track_time_interval(
            self.hass,
            self._async_map_tick,
            timedelta(seconds=self.map_update_seconds),
            name=f"{DOMAIN} map tick {self.entry.entry_id}",
        )

    def async_start_map_timer(self) -> None:
        """Start periodic local marker interpolation after initial refresh."""
        self._map_timer_started = True
        self._reschedule_map_timer()

    def async_stop_map_timer(self) -> None:
        """Stop the local map tick timer (called on unload)."""
        self._map_timer_started = False
        self._cancel_map_timer()

    async def _async_map_tick(self, now: datetime) -> None:
        """Move map markers between data refreshes using cached geometry."""
        if self._map_tick_lock.locked() or self.map_update_seconds <= 0:
            return
        async with self._map_tick_lock:
            if self.data is None or not self._map_passages:
                return
            passages = list(self._map_passages)
            shape_cache = self._map_shape_cache
            rt_feed = self._map_rt_feed
            tick_now = dt_util.utcnow()
            try:
                positions = await self.hass.async_add_executor_job(
                    lambda: compute_tick_positions(
                        self.index_path,
                        passages,
                        shape_cache,
                        tick_now,
                        latitude=self.latitude,
                        longitude=self.longitude,
                        map_radius_km=self.map_radius_km,
                        max_map_trains=self.max_map_trains,
                        map_passed_minutes=self.map_passed_minutes,
                        rt_feed=rt_feed,
                    )
                )
            except (sqlite3.Error, OSError, ValueError) as err:
                _LOGGER.debug("RailRadar map tick failed: %s", err)
                return
            if self.data is None:
                return
            self.data.map_trains = positions
            for listener in list(self._map_listeners):
                listener()

    def options_changed_point(self, entry: ConfigEntry) -> bool:
        """Return True if entry.data differs from the coordinator's snapshot."""
        return dict(entry.data) != self._data_snapshot

    def apply_options(self, entry: ConfigEntry) -> None:
        """Apply changed options without reloading the config entry.

        Entities stay available while the next refresh recomputes passages
        and map positions with the new settings. A changed point or radius
        is not handled here because it requires rebuilding the SQLite index;
        that is done by a full reload in the update listener.
        """
        options = {**entry.options}
        self.horizon_minutes = int(
            options.get(CONF_HORIZON_MINUTES, DEFAULT_HORIZON_MINUTES)
        )
        self.list_size = int(options.get(CONF_LIST_SIZE, DEFAULT_LIST_SIZE))
        self.map_radius_km = float(
            options.get(CONF_MAP_RADIUS_KM, DEFAULT_MAP_RADIUS_KM)
        )
        self.max_map_trains = int(
            options.get(CONF_MAX_MAP_TRAINS, DEFAULT_MAX_MAP_TRAINS)
        )
        self.approaching_lead_minutes = int(
            options.get(
                CONF_APPROACHING_LEAD_MINUTES, DEFAULT_APPROACHING_LEAD_MINUTES
            )
        )
        self.recently_passed_minutes = int(
            options.get(
                CONF_RECENTLY_PASSED_MINUTES, DEFAULT_RECENTLY_PASSED_MINUTES
            )
        )
        self.map_passed_minutes = int(
            options.get(CONF_MAP_PASSED_MINUTES, DEFAULT_MAP_PASSED_MINUTES)
        )
        old_map_update_seconds = self.map_update_seconds
        self.map_update_seconds = int(
            options.get(CONF_MAP_UPDATE_SECONDS, DEFAULT_MAP_UPDATE_SECONDS)
        )
        if self.map_update_seconds != old_map_update_seconds and self._map_timer_started:
            self._reschedule_map_timer()
        self.categories = set(options.get(CONF_CATEGORIES, DEFAULT_CATEGORIES))
        self.static_refresh_days = int(
            options.get(CONF_STATIC_REFRESH_DAYS, DEFAULT_STATIC_REFRESH_DAYS)
        )
        self.live_mode = str(options.get(CONF_LIVE_MODE, DEFAULT_LIVE_MODE))
        self.openboards_api_key = str(options.get(CONF_OPENBOARDS_API_KEY) or "")
        self.openboards_client_id = str(
            options.get(CONF_OPENBOARDS_CLIENT_ID) or ""
        )
        self.openboards_fallback = bool(
            options.get(CONF_OPENBOARDS_FALLBACK, DEFAULT_OPENBOARDS_FALLBACK)
        )
        self.gtfs_fill_interval_seconds = int(
            options.get(
                CONF_GTFS_FILL_INTERVAL_SECONDS, DEFAULT_GTFS_FILL_INTERVAL_SECONDS
            )
        )
        # A saved option change (e.g. new credentials) should retry OpenBoards
        # immediately instead of waiting for the auth backoff to expire.
        self._openboards_backoff_until = None
        self._openboards_auth_failed = False
        interval = int(
            options.get(
                CONF_UPDATE_INTERVAL_SECONDS, DEFAULT_UPDATE_INTERVAL_SECONDS
            )
        )
        new_interval = timedelta(seconds=interval)
        if new_interval != self.update_interval:
            self.update_interval = new_interval
            # Reschedule the pending timer immediately so a shortened
            # interval takes effect before the next refresh finishes.
            self._schedule_refresh()

    async def async_initial_setup(self) -> None:
        """Ensure the static index exists before entities are created."""
        try:
            path = await self.feed_manager.async_ensure_index(
                self.entry.entry_id,
                self.latitude,
                self.longitude,
                self.radius,
                self.static_refresh_days,
            )
        except Exception as err:
            raise ConfigEntryNotReady(
                f"RailRadar static timetable could not be prepared: {err}"
            ) from err
        if path is None:
            raise ConfigEntryNotReady("RailRadar static timetable is not available")
        self.index_path = path

    async def _async_fetch_rt(self) -> tuple[RtFeed | None, str | None]:
        """Fetch and parse the free DELFI/gtfs.de realtime feed."""
        session = async_get_clientsession(self.hass)
        headers = {
            "User-Agent": f"RailRadar/{VERSION} (Home Assistant custom integration)",
            "Accept-Encoding": "gzip",
        }
        if self._rt_etag:
            headers["If-None-Match"] = self._rt_etag
        try:
            async with session.get(
                GTFS_REALTIME_URL, headers=headers, timeout=RT_TIMEOUT
            ) as resp:
                if resp.status == 304 and self._rt_feed is not None:
                    feed = self._rt_feed
                else:
                    resp.raise_for_status()
                    payload = await resp.read()
                    etag = resp.headers.get("ETag")
                    if etag:
                        self._rt_etag = etag
                    feed = await self.hass.async_add_executor_job(parse_feed, payload)
        except (aiohttp.ClientError, TimeoutError, OSError, ValueError) as err:
            return None, f"GTFS-RT nicht erreichbar: {err}"
        except Exception as err:
            return None, f"GTFS-RT konnte nicht gelesen werden: {err}"
        if feed.timestamp is not None:
            age = datetime.now(tz=UTC).timestamp() - feed.timestamp
            if age > RT_STALE_SECONDS:
                return None, f"GTFS-RT ist veraltet ({int(age)} s alt)"
        self._rt_feed = feed
        self._gtfs_fetched_at = dt_util.utcnow()
        return feed, None

    async def _async_fetch_openboards(
        self, now: datetime, directory: StationDirectory
    ) -> tuple[RtFeed | None, str | None]:
        """Fetch realtime data from DB OpenBoards for the relevant stations."""
        if self._openboards_backoff_until is not None:
            if now < self._openboards_backoff_until:
                remaining = int(
                    (self._openboards_backoff_until - now).total_seconds()
                ) + 1
                return (
                    None,
                    "DB OpenBoards: Zugangsdaten abgelehnt "
                    f"(nächster Versuch in {remaining} s)",
                )
            self._openboards_backoff_until = None
        plan = await self.hass.async_add_executor_job(
            lambda: plan_openboards_queries(
                self.index_path,
                now,
                self.horizon_minutes,
                self.categories,
                directory,
            )
        )
        if not plan.stations:
            return (
                None,
                "DB OpenBoards: keine passenden DB-Bahnhöfe für die anstehenden Züge gefunden",
            )
        client = OpenBoardsClient(
            async_get_clientsession(self.hass),
            self.openboards_api_key,
            self.openboards_client_id,
        )
        try:
            boards = await client.async_fetch_boards(
                plan,
                now - timedelta(minutes=15),
                now + timedelta(minutes=max(self.horizon_minutes, 60) + 30),
            )
        except OpenBoardsAuthError as err:
            self._openboards_auth_failed = True
            self._openboards_backoff_until = now + timedelta(
                seconds=OPENBOARDS_AUTH_BACKOFF_SECONDS
            )
            return None, f"DB OpenBoards: Zugangsdaten abgelehnt ({err})"
        except OpenBoardsError as err:
            return None, f"DB OpenBoards nicht erreichbar: {err}"
        if not boards:
            return None, "DB OpenBoards lieferte keine Tafeln"
        feed = await self.hass.async_add_executor_job(
            build_feed_from_boards, now, plan, boards
        )
        if feed is not None:
            self._openboards_auth_failed = False
            self._openboards_backoff_until = None
        return feed, None

    @staticmethod
    def _live_stats(feed: RtFeed | None) -> dict[str, Any]:
        """Return statistics about a fetched OpenBoards feed."""
        return {"openboards_trip_ids": set(feed.trips) if feed is not None else set()}

    async def _async_fetch_hybrid(
        self, now: datetime
    ) -> tuple[RtFeed | None, str | None, str, dict[str, Any]]:
        """Use OpenBoards as primary source and GTFS-RT as gap filler."""
        credentials = bool(self.openboards_api_key and self.openboards_client_id)
        if not credentials:
            # Hybrid without credentials is simply the free GTFS-RT feed and
            # keeps the normal refresh interval.
            self._openboards_auth_failed = False
            feed, error = await self._async_fetch_rt()
            return feed, error, "gtfs-rt", {}

        async def _fetch_openboards() -> tuple[RtFeed | None, str | None]:
            try:
                directory = await self.feed_manager.async_ensure_station_directory()
                return await self._async_fetch_openboards(now, directory)
            except Exception as err:
                return None, f"OpenStation/DB OpenBoards nicht verfügbar: {err}"

        # The gap filler runs on its own slower cadence. When it is due, fetch
        # OpenBoards and GTFS-RT concurrently to keep the refresh latency low.
        due = (
            self._gtfs_fetched_at is None
            or (now - self._gtfs_fetched_at).total_seconds()
            >= self.gtfs_fill_interval_seconds
        )
        if due:
            openboards_result, gtfs_result = await asyncio.gather(
                _fetch_openboards(), self._async_fetch_rt()
            )
            (openboards_feed, openboards_error) = openboards_result
            fetched_gtfs, gtfs_error = gtfs_result
        else:
            (openboards_feed, openboards_error) = await _fetch_openboards()
            fetched_gtfs, gtfs_error = None, None

        if openboards_feed is not None:
            if self._openboards_failure_logged:
                _LOGGER.info("RailRadar DB OpenBoards data is available again")
            self._openboards_failure_logged = False
        elif not self._openboards_failure_logged:
            _LOGGER.warning(
                "RailRadar: DB OpenBoards unavailable, GTFS-RT continues as sole source: %s",
                openboards_error,
            )
            self._openboards_failure_logged = True

        gtfs_feed: RtFeed | None = self._rt_feed
        if due:
            if fetched_gtfs is not None:
                gtfs_feed = fetched_gtfs
                self._rt_feed = fetched_gtfs
                self._gtfs_fetched_at = now
                if self._gtfs_fill_failure_logged:
                    _LOGGER.info("RailRadar GTFS-RT gap filler is available again")
                self._gtfs_fill_failure_logged = False
            elif self._rt_feed is not None:
                gtfs_feed = self._rt_feed
                if not self._gtfs_fill_failure_logged:
                    _LOGGER.warning(
                        "RailRadar GTFS-RT gap filler unavailable, using the last feed: %s",
                        gtfs_error,
                    )
                    self._gtfs_fill_failure_logged = True
            elif not self._gtfs_fill_failure_logged:
                _LOGGER.warning(
                    "RailRadar GTFS-RT gap filler unavailable: %s", gtfs_error
                )
                self._gtfs_fill_failure_logged = True

        stats = self._live_stats(openboards_feed)
        if openboards_feed is not None and gtfs_feed is not None:
            merged = await self.hass.async_add_executor_job(
                merge_feeds, now, openboards_feed, gtfs_feed
            )
            error = (
                f"GTFS-RT-Lückenfüller nutzt zuletzt geladene Daten: {gtfs_error}"
                if gtfs_error
                else None
            )
            return merged, error, "hybrid", stats
        if openboards_feed is not None:
            error = (
                f"GTFS-RT-Lückenfüller nicht verfügbar: {gtfs_error}"
                if gtfs_error
                else None
            )
            return openboards_feed, error, "openboards", stats
        if gtfs_feed is not None:
            return gtfs_feed, None, "gtfs-rt", {}
        return (
            None,
            f"OpenBoards: {openboards_error}; GTFS-RT: {gtfs_error}",
            "hybrid",
            {},
        )

    async def _async_fetch_live(
        self, now: datetime
    ) -> tuple[RtFeed | None, str | None, str, dict[str, Any]]:
        """Fetch live data according to the configured live mode."""
        credentials = bool(self.openboards_api_key and self.openboards_client_id)
        if self.live_mode == LIVE_MODE_GTFS_RT:
            self._openboards_auth_failed = False
            feed, error = await self._async_fetch_rt()
            return feed, error, "gtfs-rt", {}
        if self.live_mode == LIVE_MODE_HYBRID:
            return await self._async_fetch_hybrid(now)
        if self.live_mode == LIVE_MODE_OPENBOARDS:
            if not credentials:
                self._openboards_auth_failed = False
                return (
                    None,
                    "DB OpenBoards ist nicht konfiguriert (API-Key und Client-ID fehlen)",
                    "openboards",
                    {},
                )
            try:
                directory = await self.feed_manager.async_ensure_station_directory()
                feed, error = await self._async_fetch_openboards(now, directory)
            except Exception as err:
                feed, error = None, f"OpenStation/DB OpenBoards nicht verfügbar: {err}"
            if feed is not None:
                return feed, None, "openboards", self._live_stats(feed)
            return None, error, "openboards", {}

        # "auto": OpenBoards with GTFS-RT fallback, but no parallel loading.
        if not credentials:
            self._openboards_auth_failed = False
        if credentials:
            try:
                directory = await self.feed_manager.async_ensure_station_directory()
                feed, error = await self._async_fetch_openboards(now, directory)
            except Exception as err:
                feed, error = None, f"OpenStation/DB OpenBoards nicht verfügbar: {err}"
            if feed is not None:
                if self._openboards_failure_logged:
                    _LOGGER.info("RailRadar DB OpenBoards data is available again")
                self._openboards_failure_logged = False
                return feed, None, "openboards", self._live_stats(feed)
            if not self.openboards_fallback:
                return None, error, "openboards", {}
            if not self._openboards_failure_logged:
                _LOGGER.warning(
                    "RailRadar: DB OpenBoards unavailable, falling back to GTFS-RT: %s",
                    error,
                )
                self._openboards_failure_logged = True
        feed, error = await self._async_fetch_rt()
        return feed, error, "gtfs-rt", {}

    def _log_rt_state(self, ok: bool, error: str | None) -> None:
        if not ok and self._rt_available is not False:
            _LOGGER.warning(
                "RailRadar realtime data unavailable, falling back to schedule only: %s",
                error,
            )
        elif ok and self._rt_available is False:
            _LOGGER.info("RailRadar realtime data is available again")
        self._rt_available = ok

    def _async_update_repairs(self, meta: IndexMeta) -> None:
        issue_id = f"no_trips_{self.entry.entry_id}"
        if meta.trip_count == 0:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="no_trips",
                translation_placeholders={
                    "name": self.entry.title,
                    "radius": str(int(round(self.radius))),
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

        auth_issue_id = f"openboards_auth_{self.entry.entry_id}"
        if self._openboards_auth_failed:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                auth_issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="openboards_auth_failed",
                translation_placeholders={"name": self.entry.title},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, auth_issue_id)

        static_issue_id = f"static_refresh_{self.entry.entry_id}"
        if self._static_refresh_error:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                static_issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="static_refresh_failed",
                translation_placeholders={
                    "name": self.entry.title,
                    "error": self._static_refresh_error[:200],
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, static_issue_id)

    async def _async_update_data(self) -> PointData:
        """Refresh static index if due, fetch realtime and compute passages."""
        try:
            index_path = await self.feed_manager.async_ensure_index(
                self.entry.entry_id,
                self.latitude,
                self.longitude,
                self.radius,
                self.static_refresh_days,
            )
        except Exception as err:
            if not self.index_path.exists():
                raise UpdateFailed(f"Static timetable unavailable: {err}") from err
            self._static_refresh_error = str(err)
            if not self._index_missing_logged:
                _LOGGER.warning(
                    "RailRadar could not refresh the static timetable, keeping the existing index: %s",
                    err,
                )
                self._index_missing_logged = True
            index_path = self.index_path
        else:
            if index_path is not None:
                self.index_path = index_path
            self._index_missing_logged = False
            # FeedManager keeps working with an existing index when a refresh
            # fails and reports the failure separately for the repair issue.
            self._static_refresh_error = self.feed_manager.last_index_error(
                self.entry.entry_id
            )

        now = dt_util.utcnow()
        rt_feed, rt_error, rt_source, live_stats = await self._async_fetch_live(now)
        rt_ok = rt_feed is not None
        self._log_rt_state(rt_ok, rt_error)

        shape_cache: dict[str, ShapeRecord | None] = {}
        try:
            meta, passages, positions = await self.hass.async_add_executor_job(
                lambda: compute_from_index(
                    self.index_path,
                    now,
                    latitude=self.latitude,
                    longitude=self.longitude,
                    horizon_minutes=self.horizon_minutes,
                    categories=self.categories,
                    map_radius_km=self.map_radius_km,
                    max_map_trains=self.max_map_trains,
                    rt_feed=rt_feed if rt_ok else None,
                    recently_passed_minutes=self.recently_passed_minutes,
                    map_passed_minutes=self.map_passed_minutes,
                    shape_cache=shape_cache,
                )
            )
        except (sqlite3.Error, OSError, ValueError) as err:
            raise UpdateFailed(f"RailRadar index could not be read: {err}") from err
        # Cache the inputs needed for local map ticks between refreshes.
        self._map_passages = list(passages)
        self._map_shape_cache = shape_cache
        self._map_rt_feed = rt_feed if rt_ok else None

        self._async_update_repairs(meta)

        upcoming = [passage for passage in passages if not passage.passed]
        list_floor = (
            now.timestamp()
            - PASSAGE_GRACE_SECONDS
            - max(0.0, self.recently_passed_minutes) * 60.0
        )
        recently_passed = [
            passage
            for passage in passages
            if passage.passed and passage.estimated.timestamp() >= list_floor
        ]

        newly_passed: list[Passage] = []
        if self._previous_upcoming is not None and self.data is not None:
            previous_update = self.data.updated_at
            for old in self._previous_upcoming:
                # Fire once when the estimated passage time lies between the
                # previous and the current coordinator update.
                if previous_update < old.estimated <= now:
                    newly_passed.append(old)
        self._previous_upcoming = list(upcoming)

        openboards_ids: set[str] = live_stats.get("openboards_trip_ids", set())
        openboards_matched = sum(
            1 for passage in upcoming if passage.trip_id in openboards_ids
        )
        gtfs_fill_matched = sum(
            1
            for passage in upcoming
            if passage.realtime and passage.trip_id not in openboards_ids
        )
        gtfs_fill_age = (
            int(max(0.0, now.timestamp() - self._gtfs_fetched_at.timestamp()))
            if self._gtfs_fetched_at is not None
            else None
        )

        return PointData(
            upcoming=upcoming,
            next_train=upcoming[0] if upcoming else None,
            map_trains=positions,
            newly_passed=newly_passed,
            index_meta=meta,
            rt_ok=rt_ok,
            rt_timestamp=rt_feed.timestamp if rt_feed is not None else None,
            rt_error=rt_error,
            rt_source=rt_source,
            recently_passed=recently_passed,
            openboards_matched=openboards_matched,
            gtfs_fill_matched=gtfs_fill_matched,
            gtfs_fill_age_seconds=gtfs_fill_age,
            updated_at=now,
        )
