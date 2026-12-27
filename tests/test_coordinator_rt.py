"""Tests for the realtime HTTP fetch paths of the coordinator."""

from __future__ import annotations

from unittest.mock import patch

import aiohttp
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.railradar.const import CONF_LOCATION, CONF_NAME, DOMAIN
from custom_components.railradar.coordinator import RailRadarCoordinator
from custom_components.railradar.feed_manager import FeedManager

ENTRY_DATA = {
    CONF_NAME: "Test Bridge",
    CONF_LOCATION: {"latitude": 48.0, "longitude": 11.02, "radius": 150.0},
}


class _Resp:
    def __init__(self, status: int = 200, payload: bytes = b"", etag: str | None = '"rt-1"') -> None:
        self.status = status
        self._payload = payload
        self.headers = {"ETag": etag} if etag else {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientError(f"HTTP {self.status}")

    async def read(self) -> bytes:
        return self._payload


class _Session:
    def __init__(self, items) -> None:
        self.items = list(items)
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


async def _make_coordinator(hass: HomeAssistant, index_path, rt_feed) -> RailRadarCoordinator:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, options={}, entry_id="rt_entry")
    manager = FeedManager(hass)
    coordinator = RailRadarCoordinator(hass, entry, manager)
    coordinator._rt_feed = None
    return coordinator


async def test_fetch_rt_success_and_304(hass: HomeAssistant, index_path, rt_payload, rt_feed, freezer) -> None:
    """The realtime fetch parses a 200 response and reuses it on 304."""
    freezer.move_to("2026-12-27T08:10:30+00:00")
    coordinator = await _make_coordinator(hass, index_path, rt_feed)
    session = _Session([_Resp(200, rt_payload), _Resp(304, b"", etag=None)])
    with patch(
        "custom_components.railradar.coordinator.async_get_clientsession",
        return_value=session,
    ):
        feed, error = await coordinator._async_fetch_rt()
        assert error is None
        assert feed is not None
        assert len(feed.trips) == 3
        assert coordinator._rt_etag == '"rt-1"'
        assert session.calls[0][0].endswith("realtime-free.pb")
        assert "If-None-Match" not in session.calls[0][1]["headers"]

        # Second request sends the ETag and accepts 304.
        feed2, error2 = await coordinator._async_fetch_rt()
    assert error2 is None
    assert feed2 is feed
    assert session.calls[1][1]["headers"]["If-None-Match"] == '"rt-1"'


async def test_fetch_rt_errors(hass: HomeAssistant, index_path, rt_feed, freezer) -> None:
    """Network, HTTP, malformed and stale feeds return translated error strings."""
    freezer.move_to("2026-12-27T08:10:30+00:00")
    coordinator = await _make_coordinator(hass, index_path, rt_feed)

    for item in (
        aiohttp.ClientError("offline"),
        _Resp(503),
        _Resp(200, b"not-a-protobuf"),
    ):
        session = _Session([item])
        with patch(
            "custom_components.railradar.coordinator.async_get_clientsession",
            return_value=session,
        ):
            feed, error = await coordinator._async_fetch_rt()
        assert feed is None
        assert error is not None
        assert "GTFS-RT" in error

    # A feed with a timestamp far in the past is rejected as stale.
    freezer.move_to("2026-12-27T08:40:30+00:00")
    # Build a valid feed with an old timestamp.
    from google.transit import gtfs_realtime_pb2 as pb

    msg = pb.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    msg.header.timestamp = 1_000_000
    session = _Session([_Resp(200, msg.SerializeToString())])
    with patch(
        "custom_components.railradar.coordinator.async_get_clientsession",
        return_value=session,
    ):
        feed, error = await coordinator._async_fetch_rt()
    assert feed is None
    assert error is not None and "veraltet" in error


async def test_log_rt_state_transitions(hass: HomeAssistant, index_path, rt_feed, caplog) -> None:
    """Realtime failures and recoveries are logged once per transition."""
    coordinator = await _make_coordinator(hass, index_path, rt_feed)
    with caplog.at_level("INFO"):
        coordinator._log_rt_state(False, "down")
        coordinator._log_rt_state(False, "down")
        coordinator._log_rt_state(True, None)
        coordinator._log_rt_state(True, None)
        coordinator._log_rt_state(False, "down again")
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    infos = [r for r in caplog.records if r.levelname == "INFO"]
    assert len(warnings) == 2
    assert len(infos) == 1


async def test_coordinator_update_failure_without_index(hass: HomeAssistant, freezer) -> None:
    """A missing index and failing static setup marks the update as failed."""
    freezer.move_to("2026-12-27T08:10:30+00:00")
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, options={}, entry_id="missing_entry")
    manager = FeedManager(hass)
    coordinator = RailRadarCoordinator(hass, entry, manager)
    assert not coordinator.index_path.exists()

    async def fail_index(self, *args, **kwargs):
        raise OSError("no index")

    async def no_rt(self):
        return None, "offline"

    with (
        patch.object(FeedManager, "async_ensure_index", fail_index),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", no_rt),
    ):
        await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    assert coordinator.data is None


async def test_coordinator_update_database_error(hass: HomeAssistant, index_path, rt_feed, freezer) -> None:
    """A corrupt/unreadable index results in a failed update."""
    freezer.move_to("2026-12-27T08:10:30+00:00")
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, options={}, entry_id="broken_entry")
    coordinator = RailRadarCoordinator(hass, entry, FeedManager(hass))
    coordinator.index_path = index_path  # exists, so no UpdateFailed before compute

    async def ensure(self, *args, **kwargs):
        return index_path

    async def no_rt(self):
        return None, None

    import sqlite3

    with (
        patch.object(FeedManager, "async_ensure_index", ensure),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", no_rt),
        patch(
            "custom_components.railradar.coordinator.compute_from_index",
            side_effect=sqlite3.DatabaseError("corrupt"),
        ),
    ):
        await coordinator.async_refresh()
    assert coordinator.last_update_success is False
