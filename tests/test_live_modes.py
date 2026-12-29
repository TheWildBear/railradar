"""Tests for DB OpenBoards and fallback live modes in the coordinator."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.railradar.const import (
    CONF_APPROACHING_LEAD_MINUTES,
    CONF_CATEGORIES,
    CONF_HORIZON_MINUTES,
    CONF_LIST_SIZE,
    CONF_LIVE_MODE,
    CONF_LOCATION,
    CONF_MAP_RADIUS_KM,
    CONF_MAX_MAP_TRAINS,
    CONF_NAME,
    CONF_OPENBOARDS_API_KEY,
    CONF_OPENBOARDS_CLIENT_ID,
    CONF_OPENBOARDS_FALLBACK,
    CONF_STATIC_REFRESH_DAYS,
    CONF_UPDATE_INTERVAL_SECONDS,
    DOMAIN,
)
from custom_components.railradar.coordinator import RailRadarCoordinator
from custom_components.railradar.diagnostics import async_get_config_entry_diagnostics
from custom_components.railradar.feed_manager import FeedManager
from custom_components.railradar.openboards import OpenBoardsAuthError, OpenBoardsClient
from custom_components.railradar.openstation import StationDirectory

ENTRY_DATA = {
    CONF_NAME: "Test Bridge",
    CONF_LOCATION: {"latitude": 48.0, "longitude": 11.02, "radius": 150.0},
}


def _options(**extra):
    return {
        CONF_HORIZON_MINUTES: 180,
        CONF_LIST_SIZE: 5,
        CONF_APPROACHING_LEAD_MINUTES: 5,
        CONF_MAP_RADIUS_KM: 20.0,
        CONF_MAX_MAP_TRAINS: 10,
        CONF_UPDATE_INTERVAL_SECONDS: 60,
        CONF_STATIC_REFRESH_DAYS: 7,
        CONF_CATEGORIES: ["regional", "sbahn", "long_distance"],
        **extra,
    }


def _directory() -> StationDirectory:
    return StationDirectory(
        [
            ("Alpha", "8000001"),
            ("Beta", "8000002"),
            ("Gamma", "8000003"),
            ("Delta", "8000004"),
        ]
    )


def _entry(entry_id: str, **extra) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test Bridge",
        unique_id="48.0000,11.0200",
        data=ENTRY_DATA,
        options=_options(**extra),
        entry_id=entry_id,
    )
    return entry


def _boards() -> dict:
    def ep(day_hour: int, day_minute: int, extra_s: int = 0) -> str:
        from datetime import UTC, datetime

        stamp = datetime(2026, 12, 27, day_hour, day_minute, tzinfo=UTC).timestamp() + extra_s
        return datetime.fromtimestamp(stamp, tz=UTC).isoformat().replace("+00:00", "Z")

    def entry(line: str, planned: str, actual: str, cancelled: bool = False) -> dict:
        return {
            "timeSchedule": planned,
            "time": actual,
            "cancelled": cancelled,
            "transport": {"line": {"name": line}},
        }

    return {
        "8000002": (
            [
                entry("RE 1", ep(7, 9), ep(7, 9, 80)),
                entry("S 1", ep(8, 9), ep(8, 9), True),
            ],
            None,
        ),
        "8000003": (
            None,
            [
                entry("RE1", ep(7, 20), ep(7, 20, 120)),
                entry("S1", ep(8, 20), ep(8, 20), True),
            ],
        ),
        "8000001": ([entry("ICE 99", ep(9, 0), ep(9, 0, 60))], None),
        "8000004": (None, [entry("ICE 99", ep(9, 20), ep(9, 20, 60))]),
    }


def _patches(index_path, directory=None, boards=None, auth_error=False):
    async def ensure_index(self, entry_id, latitude, longitude, radius, refresh_days, *, force=False):
        return index_path

    async def station_dir(self):
        return directory or _directory()

    async def fetch_boards(self, plan, time_start, time_end, **kwargs):
        if auth_error:
            raise OpenBoardsAuthError("HTTP 401")
        return boards if boards is not None else _boards()

    return (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(FeedManager, "async_ensure_station_directory", station_dir),
        patch.object(OpenBoardsClient, "async_fetch_boards", fetch_boards),
    )


async def test_openboards_only_mode_success(hass: HomeAssistant, index_path, frozen_time) -> None:
    """With credentials the coordinator uses DB OpenBoards and not GTFS-RT."""
    entry = _entry(
        "ob_entry",
        **{
            CONF_LIVE_MODE: "openboards",
            CONF_OPENBOARDS_API_KEY: "test-key",
            CONF_OPENBOARDS_CLIENT_ID: "test-client",
        },
    )
    entry.add_to_hass(hass)

    async def must_not_fetch_gtfs(self):
        raise AssertionError("GTFS-RT must not be used in openboards-only mode")

    p1, p2, p3 = _patches(index_path)
    with p1, p2, p3, patch.object(RailRadarCoordinator, "_async_fetch_rt", must_not_fetch_gtfs):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is True
    assert coordinator.data.rt_source == "openboards"
    assert coordinator.data.rt_error is None
    upcoming = {p.trip_key: p for p in coordinator.data.upcoming}
    assert upcoming["rv:T_RE"].delay_seconds == 100
    assert upcoming["rv:T_RE"].realtime is True
    assert upcoming["fv:T_ICE"].delay_seconds == 60
    assert "rv:T_S" not in upcoming  # cancelled on both boards

    status = hass.states.get("sensor.test_bridge_data_status")
    assert status is not None
    assert status.state == "realtime"
    assert status.attributes["realtime_source"] == "openboards"
    assert status.attributes["realtime_error"] is None

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["entry"]["options"][CONF_OPENBOARDS_API_KEY] == "**REDACTED**"
    assert "test-key" not in json.dumps(diagnostics)
    assert diagnostics["coordinator"]["realtime_source"] == "openboards"


async def test_auto_falls_back_when_station_directory_fails(hass: HomeAssistant, index_path, rt_feed, frozen_time, caplog) -> None:
    """In auto mode an OpenStation/OpenBoards failure falls back to GTFS-RT."""
    entry = _entry(
        "auto_entry",
        **{
            CONF_LIVE_MODE: "auto",
            CONF_OPENBOARDS_API_KEY: "test-key",
            CONF_OPENBOARDS_CLIENT_ID: "test-client",
            CONF_OPENBOARDS_FALLBACK: True,
        },
    )
    entry.add_to_hass(hass)

    async def ensure_index(self, *args, **kwargs):
        return index_path

    async def broken_directory(self):
        raise OSError("OpenStation offline")

    async def gtfs_rt(self):
        return rt_feed, None

    with (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(FeedManager, "async_ensure_station_directory", broken_directory),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_rt),
        caplog.at_level("WARNING"),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is True
    assert coordinator.data.rt_source == "gtfs-rt"
    assert coordinator.data.rt_error is None
    assert "falling back to GTFS-RT" in caplog.text
    status = hass.states.get("sensor.test_bridge_data_status")
    assert status is not None and status.attributes["realtime_source"] == "gtfs-rt"


async def test_auto_falls_back_on_openboards_auth_error(hass: HomeAssistant, index_path, rt_feed, frozen_time, caplog) -> None:
    """Rejected OpenBoards credentials trigger the GTFS-RT fallback in auto mode."""
    entry = _entry(
        "auto_auth_entry",
        **{
            CONF_LIVE_MODE: "auto",
            CONF_OPENBOARDS_API_KEY: "bad-key",
            CONF_OPENBOARDS_CLIENT_ID: "client",
        },
    )
    entry.add_to_hass(hass)

    async def gtfs_rt(self):
        return rt_feed, None

    p1, p2, p3 = _patches(index_path, auth_error=True)
    with p1, p2, p3, patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_rt), caplog.at_level("WARNING"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is True
    assert coordinator.data.rt_source == "gtfs-rt"
    assert "Zugangsdaten abgelehnt" in caplog.text


async def test_openboards_only_auth_error_stays_schedule_only(hass: HomeAssistant, index_path, frozen_time) -> None:
    """In openboards-only mode a failure does not silently use GTFS-RT."""
    entry = _entry(
        "ob_auth_entry",
        **{
            CONF_LIVE_MODE: "openboards",
            CONF_OPENBOARDS_API_KEY: "bad-key",
            CONF_OPENBOARDS_CLIENT_ID: "client",
            CONF_OPENBOARDS_FALLBACK: True,
        },
    )
    entry.add_to_hass(hass)

    async def must_not_fetch_gtfs(self):
        raise AssertionError("GTFS-RT must not be used in openboards-only mode")

    p1, p2, p3 = _patches(index_path, auth_error=True)
    with p1, p2, p3, patch.object(RailRadarCoordinator, "_async_fetch_rt", must_not_fetch_gtfs):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is False
    assert coordinator.data.rt_source == "openboards"
    assert coordinator.data.rt_error is not None
    assert "Zugangsdaten abgelehnt" in coordinator.data.rt_error
    status = hass.states.get("sensor.test_bridge_data_status")
    assert status is not None
    assert status.state == "schedule_only"
    assert "Zugangsdaten abgelehnt" in status.attributes["realtime_error"]
    # Schedule data is still available, including the S-Bahn.
    upcoming = hass.states.get("sensor.test_bridge_upcoming_trains")
    assert upcoming is not None and upcoming.state == "4"


async def test_openboards_only_without_credentials(hass: HomeAssistant, index_path, frozen_time) -> None:
    """OpenBoards-only mode without credentials reports a helpful error."""
    entry = _entry("ob_nocreds_entry", **{CONF_LIVE_MODE: "openboards"})
    entry.add_to_hass(hass)

    async def ensure_index(self, *args, **kwargs):
        return index_path

    async def must_not_fetch_gtfs(self):
        raise AssertionError("GTFS-RT must not be used without credentials in openboards-only mode")

    with (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", must_not_fetch_gtfs),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is False
    assert coordinator.data.rt_source == "openboards"
    assert "nicht konfiguriert" in coordinator.data.rt_error


async def test_auto_without_credentials_uses_gtfs_rt(hass: HomeAssistant, index_path, rt_feed, frozen_time) -> None:
    """Auto mode without stored credentials keeps using the free GTFS-RT feed."""
    entry = _entry("auto_plain_entry", **{CONF_LIVE_MODE: "auto"})
    entry.add_to_hass(hass)

    async def ensure_index(self, *args, **kwargs):
        return index_path

    async def gtfs_rt(self):
        return rt_feed, None

    with (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(FeedManager, "async_ensure_station_directory", side_effect=AssertionError("must not download OpenStation")),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_rt),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.runtime_data.data.rt_source == "gtfs-rt"
    assert entry.runtime_data.data.rt_ok is True


def _boards_ice_only() -> dict:
    return {
        "8000001": ([{"timeSchedule": "2026-12-27T09:00:00Z", "time": "2026-12-27T09:01:00Z", "cancelled": False, "transport": {"line": {"name": "ICE 99"}}}], None),
        "8000004": (None, [{"timeSchedule": "2026-12-27T09:20:00Z", "time": "2026-12-27T09:21:00Z", "cancelled": False, "transport": {"line": {"name": "ICE 99"}}}]),
    }


def _hybrid_entry(entry_id: str, **extra) -> MockConfigEntry:
    return _entry(
        entry_id,
        **{
            CONF_LIVE_MODE: "hybrid",
            CONF_OPENBOARDS_API_KEY: "test-key",
            CONF_OPENBOARDS_CLIENT_ID: "test-client",
            "gtfs_fill_interval_seconds": 180,
            **extra,
        },
    )


async def test_hybrid_merges_openboards_and_gtfs_rt(hass: HomeAssistant, index_path, rt_feed, frozen_time) -> None:
    """Hybrid overlays OpenBoards on matched trips and fills gaps with GTFS-RT."""
    entry = _hybrid_entry("hybrid_entry")
    entry.add_to_hass(hass)

    async def gtfs_rt(self):
        return rt_feed, None

    p1, p2, p3 = _patches(index_path, boards=_boards_ice_only())
    with p1, p2, p3, patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_rt):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is True
    assert coordinator.data.rt_source == "hybrid"
    assert coordinator.data.rt_error is None
    assert coordinator.data.openboards_matched == 1  # ICE
    assert coordinator.data.gtfs_fill_matched == 1  # RE1, EXTRA is schedule-only

    upcoming = {p.trip_key: p for p in coordinator.data.upcoming}
    assert set(upcoming) == {"rv:T_EXTRA", "rv:T_RE", "fv:T_ICE"}
    assert upcoming["fv:T_ICE"].delay_seconds == 60
    assert upcoming["fv:T_ICE"].data_source == "gtfs-rt+openboards"
    assert upcoming["rv:T_RE"].delay_seconds == 100
    assert upcoming["rv:T_RE"].data_source == "gtfs-rt"
    assert upcoming["rv:T_EXTRA"].data_source == "schedule"

    status = hass.states.get("sensor.test_bridge_data_status")
    assert status is not None
    assert status.state == "realtime"
    assert status.attributes["realtime_source"] == "hybrid"
    assert status.attributes["openboards_matched"] == 1
    assert status.attributes["gtfs_fill_matched"] == 1
    assert status.attributes["gtfs_fill_age_seconds"] == 0


async def test_hybrid_gtfs_fill_interval(hass: HomeAssistant, index_path, rt_feed, frozen_time) -> None:
    """The GTFS-RT gap filler is fetched only every N seconds; OpenBoards runs every refresh."""
    entry = _hybrid_entry("hybrid_interval_entry", gtfs_fill_interval_seconds=180)
    entry.add_to_hass(hass)
    calls = {"gtfs": 0, "openboards": 0}

    async def gtfs_rt(self):
        calls["gtfs"] += 1
        return rt_feed, None

    async def fetch_boards(self, plan, time_start, time_end, **kwargs):
        calls["openboards"] += 1
        return _boards_ice_only()

    async def ensure_index(self, *args, **kwargs):
        return index_path

    async def station_dir(self):
        return _directory()

    with (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(FeedManager, "async_ensure_station_directory", station_dir),
        patch.object(OpenBoardsClient, "async_fetch_boards", fetch_boards),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_rt),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator: RailRadarCoordinator = entry.runtime_data
        assert (calls["gtfs"], calls["openboards"]) == (1, 1)

        # After 60 s: OpenBoards refreshes, GTFS-RT is still cached.
        frozen_time.move_to("2026-12-27T07:11:00+00:00")
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert (calls["gtfs"], calls["openboards"]) == (1, 2)
        assert coordinator.data.rt_source == "hybrid"
        assert coordinator.data.gtfs_fill_age_seconds == 60

        # After another 130 s (190 s total): the gap filler is due again.
        frozen_time.move_to("2026-12-27T07:13:10+00:00")
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert (calls["gtfs"], calls["openboards"]) == (2, 3)
        assert coordinator.data.gtfs_fill_age_seconds == 0


async def test_hybrid_openboards_failure_uses_gtfs_only(hass: HomeAssistant, index_path, rt_feed, frozen_time, caplog) -> None:
    """If OpenBoards fails, GTFS-RT keeps the full live data running."""
    entry = _hybrid_entry("hybrid_ob_fail_entry", **{"gtfs_fill_interval_seconds": 60})
    entry.add_to_hass(hass)

    async def gtfs_rt(self):
        return rt_feed, None

    p1, p2, p3 = _patches(index_path, auth_error=True)
    with p1, p2, p3, patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_rt), caplog.at_level("WARNING"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is True
    assert coordinator.data.rt_source == "gtfs-rt"
    assert coordinator.data.openboards_matched == 0
    assert coordinator.data.gtfs_fill_matched == 2
    assert "GTFS-RT continues as sole source" in caplog.text
    assert {p.trip_key for p in coordinator.data.upcoming} == {"rv:T_EXTRA", "rv:T_RE", "fv:T_ICE"}


async def test_hybrid_gtfs_failure_keeps_openboards(hass: HomeAssistant, index_path, frozen_time, caplog) -> None:
    """If GTFS-RT fails and has no cache, matched trips still get OpenBoards data."""
    entry = _hybrid_entry("hybrid_gtfs_fail_entry")
    entry.add_to_hass(hass)

    async def gtfs_fail(self):
        return None, "GTFS-RT nicht erreichbar: offline"

    p1, p2, p3 = _patches(index_path, boards=_boards_ice_only())
    with p1, p2, p3, patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_fail), caplog.at_level("WARNING"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is True
    assert coordinator.data.rt_source == "openboards"
    assert coordinator.data.openboards_matched == 1
    assert coordinator.data.gtfs_fill_matched == 0
    assert coordinator.data.rt_error is not None
    assert "GTFS-RT-Lückenfüller nicht verfügbar" in coordinator.data.rt_error
    upcoming = {p.trip_key: p for p in coordinator.data.upcoming}
    assert upcoming["fv:T_ICE"].realtime is True
    assert upcoming["fv:T_ICE"].data_source == "openboards"
    assert upcoming["rv:T_RE"].realtime is False
    assert "GTFS-RT gap filler unavailable" in caplog.text


async def test_hybrid_both_fail_schedule_only(hass: HomeAssistant, index_path, frozen_time) -> None:
    """If both sources fail without cache, the integration reports schedule only."""
    entry = _hybrid_entry("hybrid_both_fail_entry")
    entry.add_to_hass(hass)

    async def gtfs_fail(self):
        return None, "GTFS-RT nicht erreichbar: offline"

    p1, p2, p3 = _patches(index_path, auth_error=True)
    with p1, p2, p3, patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_fail):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is False
    assert coordinator.data.rt_source == "hybrid"
    assert coordinator.data.rt_error is not None
    assert "OpenBoards" in coordinator.data.rt_error and "GTFS-RT" in coordinator.data.rt_error
    status = hass.states.get("sensor.test_bridge_data_status")
    assert status is not None and status.state == "schedule_only"


async def test_hybrid_without_credentials_fetches_gtfs_every_refresh(hass: HomeAssistant, index_path, rt_feed, frozen_time) -> None:
    """Hybrid without DB credentials behaves like the free GTFS-RT mode."""
    entry = _entry("hybrid_nocreds_entry", **{CONF_LIVE_MODE: "hybrid", "gtfs_fill_interval_seconds": 600})
    entry.add_to_hass(hass)
    calls = {"gtfs": 0}

    async def gtfs_rt(self):
        calls["gtfs"] += 1
        self._rt_feed = rt_feed
        self._gtfs_fetched_at = None
        return rt_feed, None

    async def station_dir(self):
        raise AssertionError("OpenStation must not be downloaded without credentials")

    async def ensure_index(self, *args, **kwargs):
        return index_path

    with (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(FeedManager, "async_ensure_station_directory", station_dir),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_rt),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator: RailRadarCoordinator = entry.runtime_data
        frozen_time.move_to("2026-12-27T07:10:30+00:00")
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert calls["gtfs"] == 2
    assert coordinator.data.rt_source == "gtfs-rt"
    assert coordinator.data.openboards_matched == 0
    assert coordinator.data.gtfs_fill_matched == 2


async def test_openboards_helper_errors(hass: HomeAssistant, index_path, frozen_time) -> None:
    """OpenBoards helper reports no stations, API errors and empty boards cleanly."""
    from datetime import UTC, datetime

    from custom_components.railradar.openboards import OpenBoardsError

    entry = _entry(
        "helper_entry",
        **{CONF_LIVE_MODE: "hybrid", CONF_OPENBOARDS_API_KEY: "k", CONF_OPENBOARDS_CLIENT_ID: "c"},
    )
    coordinator = RailRadarCoordinator(hass, entry, FeedManager(hass))
    coordinator.index_path = index_path
    now = datetime(2026, 12, 27, 7, 10, tzinfo=UTC)

    feed, error = await coordinator._async_fetch_openboards(now, StationDirectory([]))
    assert feed is None and "keine passenden" in error

    with patch.object(OpenBoardsClient, "async_fetch_boards", side_effect=OpenBoardsError("HTTP 500")):
        feed, error = await coordinator._async_fetch_openboards(now, _directory())
    assert feed is None and "nicht erreichbar" in error

    with patch.object(OpenBoardsClient, "async_fetch_boards", return_value={}):
        feed, error = await coordinator._async_fetch_openboards(now, _directory())
    assert feed is None and "keine Tafeln" in error


async def test_gtfs_only_mode_ignores_credentials(hass: HomeAssistant, index_path, rt_feed, frozen_time) -> None:
    """Explicit GTFS-RT mode never touches OpenStation or OpenBoards."""
    entry = _entry(
        "gtfs_only_entry",
        **{CONF_LIVE_MODE: "gtfs_rt", CONF_OPENBOARDS_API_KEY: "k", CONF_OPENBOARDS_CLIENT_ID: "c"},
    )
    entry.add_to_hass(hass)

    async def ensure_index(self, *args, **kwargs):
        return index_path

    async def gtfs_rt(self):
        return rt_feed, None

    with (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(FeedManager, "async_ensure_station_directory", side_effect=AssertionError("not in gtfs mode")),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_rt),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_source == "gtfs-rt"
    assert coordinator.data.openboards_matched == 0
    assert coordinator.data.gtfs_fill_matched == 2


async def test_openboards_only_station_directory_failure(hass: HomeAssistant, index_path, frozen_time) -> None:
    """OpenBoards-only mode reports an OpenStation failure instead of crashing."""
    entry = _entry(
        "ob_dir_fail_entry",
        **{CONF_LIVE_MODE: "openboards", CONF_OPENBOARDS_API_KEY: "k", CONF_OPENBOARDS_CLIENT_ID: "c"},
    )
    entry.add_to_hass(hass)

    async def ensure_index(self, *args, **kwargs):
        return index_path

    async def broken_dir(self):
        raise OSError("OpenStation offline")

    async def must_not_fetch_gtfs(self):
        raise AssertionError("GTFS-RT must not be used")

    with (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(FeedManager, "async_ensure_station_directory", broken_dir),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", must_not_fetch_gtfs),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is False
    assert coordinator.data.rt_source == "openboards"
    assert "OpenStation/DB OpenBoards nicht verfügbar" in coordinator.data.rt_error


async def test_auto_without_fallback_reports_openboards_error(hass: HomeAssistant, index_path, frozen_time) -> None:
    """Auto mode with fallback disabled stays schedule-only when OpenBoards fails."""
    entry = _entry(
        "auto_nofallback_entry",
        **{
            CONF_LIVE_MODE: "auto",
            CONF_OPENBOARDS_API_KEY: "k",
            CONF_OPENBOARDS_CLIENT_ID: "c",
            CONF_OPENBOARDS_FALLBACK: False,
        },
    )
    entry.add_to_hass(hass)

    async def must_not_fetch_gtfs(self):
        raise AssertionError("GTFS-RT fallback is disabled")

    p1, p2, p3 = _patches(index_path, auth_error=True)
    with p1, p2, p3, patch.object(RailRadarCoordinator, "_async_fetch_rt", must_not_fetch_gtfs):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is False
    assert coordinator.data.rt_source == "openboards"
    assert "Zugangsdaten abgelehnt" in coordinator.data.rt_error


async def test_hybrid_recovery_and_stale_gtfs_cache(hass: HomeAssistant, index_path, rt_feed, frozen_time, caplog) -> None:
    """Hybrid recovers sources, keeps the last GTFS-RT feed and logs transitions once."""
    entry = _hybrid_entry("hybrid_recovery_entry", gtfs_fill_interval_seconds=180)
    entry.add_to_hass(hass)
    gtfs_results = [(rt_feed, None), (None, "GTFS-RT nicht erreichbar: offline"), (rt_feed, None)]
    ob_calls = {"count": 0}

    async def ensure_index(self, *args, **kwargs):
        return index_path

    async def station_dir(self):
        return _directory()

    async def gtfs_rt(self):
        return gtfs_results.pop(0)

    async def fetch_boards(self, plan, time_start, time_end, **kwargs):
        ob_calls["count"] += 1
        if ob_calls["count"] == 1:
            raise OpenBoardsAuthError("HTTP 401")
        return _boards_ice_only()

    with (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(FeedManager, "async_ensure_station_directory", station_dir),
        patch.object(OpenBoardsClient, "async_fetch_boards", fetch_boards),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_rt),
        caplog.at_level("INFO"),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator: RailRadarCoordinator = entry.runtime_data
        assert coordinator.data.rt_source == "gtfs-rt"  # OpenBoards failed, GTFS works

        # After the auth backoff (5 min) and 320 s total: OpenBoards recovers,
        # GTFS-RT fails but the cached feed is used.
        frozen_time.move_to("2026-12-27T07:15:20+00:00")
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert coordinator.data.rt_source == "hybrid"
        assert coordinator.data.rt_ok is True
        assert coordinator.data.rt_error is not None
        assert "zuletzt geladene Daten" in coordinator.data.rt_error
        assert coordinator.data.openboards_matched == 1
        assert coordinator.data.gtfs_fill_matched == 1
        assert "DB OpenBoards data is available again" in caplog.text
        assert "using the last feed" in caplog.text

        # Another 200 s later: GTFS-RT succeeds again and clears the error.
        frozen_time.move_to("2026-12-27T07:18:40+00:00")
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert coordinator.data.rt_source == "hybrid"
        assert coordinator.data.rt_error is None
        assert "GTFS-RT gap filler is available again" in caplog.text


async def test_openboards_auth_backoff_and_repair_issue(
    hass: HomeAssistant, index_path, frozen_time
) -> None:
    """Rejected credentials create a repair issue, pause retries and clear on success."""
    entry = _entry(
        "ob_backoff_entry",
        **{
            CONF_LIVE_MODE: "openboards",
            CONF_OPENBOARDS_API_KEY: "bad-key",
            CONF_OPENBOARDS_CLIENT_ID: "client",
        },
    )
    entry.add_to_hass(hass)
    calls = {"count": 0}

    async def fetch_boards(self, plan, time_start, time_end, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OpenBoardsAuthError("HTTP 401")
        return _boards()

    async def ensure_index(self, *args, **kwargs):
        return index_path

    async def station_dir(self):
        return _directory()

    async def must_not_fetch_gtfs(self):
        raise AssertionError("GTFS-RT must not be used in openboards-only mode")

    with (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(FeedManager, "async_ensure_station_directory", station_dir),
        patch.object(OpenBoardsClient, "async_fetch_boards", fetch_boards),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", must_not_fetch_gtfs),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator: RailRadarCoordinator = entry.runtime_data
        issue_id = f"openboards_auth_{entry.entry_id}"
        issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
        assert issue is not None
        assert issue.translation_key == "openboards_auth_failed"
        assert calls["count"] == 1

        # Within the backoff window no new request is attempted.
        frozen_time.move_to("2026-12-27T07:11:00+00:00")
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert calls["count"] == 1
        assert "nächster Versuch" in (coordinator.data.rt_error or "")
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

        # After the backoff expires the next successful request clears the issue.
        frozen_time.move_to("2026-12-27T07:15:20+00:00")
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert calls["count"] == 2
        assert coordinator.data.rt_ok is True
        assert coordinator.data.rt_source == "openboards"
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_hybrid_fetches_openboards_and_gtfs_concurrently(
    hass: HomeAssistant, index_path, rt_feed, frozen_time
) -> None:
    """A due GTFS-RT gap fill runs in parallel with the OpenBoards request."""
    entry = _hybrid_entry("hybrid_parallel_entry")
    entry.add_to_hass(hass)
    ob_started = asyncio.Event()
    gtfs_started = asyncio.Event()

    async def fetch_boards(self, plan, time_start, time_end, **kwargs):
        ob_started.set()
        await asyncio.wait_for(gtfs_started.wait(), timeout=1)
        return _boards_ice_only()

    async def gtfs_rt(self):
        gtfs_started.set()
        await asyncio.wait_for(ob_started.wait(), timeout=1)
        return rt_feed, None

    async def ensure_index(self, *args, **kwargs):
        return index_path

    async def station_dir(self):
        return _directory()

    with (
        patch.object(FeedManager, "async_ensure_index", ensure_index),
        patch.object(FeedManager, "async_ensure_station_directory", station_dir),
        patch.object(OpenBoardsClient, "async_fetch_boards", fetch_boards),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", gtfs_rt),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator: RailRadarCoordinator = entry.runtime_data
    assert coordinator.data.rt_ok is True
    assert coordinator.data.rt_source == "hybrid"
    assert coordinator.data.openboards_matched == 1
