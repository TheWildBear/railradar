"""Tests for DB OpenBoards and fallback live modes in the coordinator."""

from __future__ import annotations

import json
from unittest.mock import patch

from homeassistant.core import HomeAssistant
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
