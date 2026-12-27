"""Data update coordinator for RailRadar."""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_APPROACHING_LEAD_MINUTES,
    CONF_CATEGORIES,
    CONF_HORIZON_MINUTES,
    CONF_LATITUDE,
    CONF_LIST_SIZE,
    CONF_LIVE_MODE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_MAP_RADIUS_KM,
    CONF_MAX_MAP_TRAINS,
    CONF_OPENBOARDS_API_KEY,
    CONF_OPENBOARDS_CLIENT_ID,
    CONF_OPENBOARDS_FALLBACK,
    CONF_RADIUS,
    CONF_STATIC_REFRESH_DAYS,
    CONF_UPDATE_INTERVAL_SECONDS,
    DEFAULT_APPROACHING_LEAD_MINUTES,
    DEFAULT_CATEGORIES,
    DEFAULT_HORIZON_MINUTES,
    DEFAULT_LIST_SIZE,
    DEFAULT_LIVE_MODE,
    DEFAULT_MAP_RADIUS_KM,
    DEFAULT_MAX_MAP_TRAINS,
    DEFAULT_OPENBOARDS_FALLBACK,
    DEFAULT_STATIC_REFRESH_DAYS,
    DEFAULT_UPDATE_INTERVAL_SECONDS,
    DOMAIN,
    GTFS_REALTIME_URL,
    LIVE_MODE_GTFS_RT,
    LIVE_MODE_OPENBOARDS,
    VERSION,
)
from .feed_manager import FeedManager
from .gtfs_rt import parse_feed
from .gtfs_static import load_calendar, read_meta
from .models import IndexMeta, Passage, PointData, RtFeed, TrainPosition
from .openboards import (
    OpenBoardsAuthError,
    OpenBoardsClient,
    OpenBoardsError,
    build_feed_from_boards,
    plan_openboards_queries,
)
from .openstation import StationDirectory
from .passages import compute_passages, compute_positions

_LOGGER = logging.getLogger(__name__)

RT_TIMEOUT = aiohttp.ClientTimeout(total=30, sock_read=20)
RT_STALE_SECONDS = 900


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
) -> tuple[IndexMeta, list[Passage], list[TrainPosition]]:
    """Read the index and compute upcoming passages and map positions."""
    conn = sqlite3.connect(f"file:{index_path}?mode=ro", uri=True)
    try:
        meta = read_meta(conn)
        calendar = load_calendar(conn)
        passages = compute_passages(
            conn, now, horizon_minutes, categories, rt_feed, calendar
        )
        positions = compute_positions(
            conn,
            passages,
            now,
            point_lat=latitude,
            point_lon=longitude,
            map_radius_km=map_radius_km,
            max_trains=max_map_trains,
            rt_feed=rt_feed,
        )
    finally:
        conn.close()
    return meta, passages, positions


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

        self.index_path = feed_manager.index_path(entry.entry_id)
        self._rt_etag: str | None = None
        self._rt_feed: RtFeed | None = None
        self._rt_available: bool | None = None
        self._openboards_failure_logged = False
        self._index_missing_logged = False
        self._previous_upcoming: list[Passage] | None = None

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
        return feed, None

    async def _async_fetch_openboards(
        self, now: datetime, directory: StationDirectory
    ) -> tuple[RtFeed | None, str | None]:
        """Fetch realtime data from DB OpenBoards for the relevant stations."""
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
            return None, f"DB OpenBoards: Zugangsdaten abgelehnt ({err})"
        except OpenBoardsError as err:
            return None, f"DB OpenBoards nicht erreichbar: {err}"
        if not boards:
            return None, "DB OpenBoards lieferte keine Tafeln"
        feed = await self.hass.async_add_executor_job(
            build_feed_from_boards, now, plan, boards
        )
        return feed, None

    async def _async_fetch_live(
        self, now: datetime
    ) -> tuple[RtFeed | None, str | None, str]:
        """Fetch live data via DB OpenBoards or the free GTFS-RT feed."""
        credentials = bool(self.openboards_api_key and self.openboards_client_id)
        use_db = self.live_mode != LIVE_MODE_GTFS_RT and credentials
        if self.live_mode == LIVE_MODE_OPENBOARDS and not credentials:
            return (
                None,
                "DB OpenBoards ist nicht konfiguriert (API-Key und Client-ID fehlen)",
                "openboards",
            )
        if use_db:
            try:
                directory = await self.feed_manager.async_ensure_station_directory()
                feed, error = await self._async_fetch_openboards(now, directory)
            except Exception as err:
                feed, error = None, f"OpenStation/DB OpenBoards nicht verfügbar: {err}"
            if feed is not None:
                if self._openboards_failure_logged:
                    _LOGGER.info("RailRadar DB OpenBoards data is available again")
                self._openboards_failure_logged = False
                return feed, None, "openboards"
            if self.live_mode == LIVE_MODE_OPENBOARDS or not self.openboards_fallback:
                return None, error, "openboards"
            if not self._openboards_failure_logged:
                _LOGGER.warning(
                    "RailRadar: DB OpenBoards unavailable, falling back to GTFS-RT: %s",
                    error,
                )
                self._openboards_failure_logged = True
        feed, error = await self._async_fetch_rt()
        return feed, error, "gtfs-rt"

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

        now = dt_util.utcnow()
        rt_feed, rt_error, rt_source = await self._async_fetch_live(now)
        rt_ok = rt_feed is not None
        self._log_rt_state(rt_ok, rt_error)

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
                )
            )
        except (sqlite3.Error, OSError, ValueError) as err:
            raise UpdateFailed(f"RailRadar index could not be read: {err}") from err

        self._async_update_repairs(meta)

        newly_passed: list[Passage] = []
        if self._previous_upcoming is not None and self.data is not None:
            previous_update = self.data.updated_at
            for old in self._previous_upcoming:
                # Fire once when the estimated passage time lies between the
                # previous and the current coordinator update.
                if previous_update < old.estimated <= now:
                    newly_passed.append(old)
        self._previous_upcoming = list(passages)

        return PointData(
            upcoming=passages,
            next_train=passages[0] if passages else None,
            map_trains=positions,
            newly_passed=newly_passed,
            index_meta=meta,
            rt_ok=rt_ok,
            rt_timestamp=rt_feed.timestamp if rt_feed is not None else None,
            rt_error=rt_error,
            rt_source=rt_source,
            updated_at=now,
        )
