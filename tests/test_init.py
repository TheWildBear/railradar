"""Integration tests for setup, entities, services and lifecycle."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.railradar.const import (
    CONF_APPROACHING_LEAD_MINUTES,
    CONF_CATEGORIES,
    CONF_HORIZON_MINUTES,
    CONF_LIST_SIZE,
    CONF_LOCATION,
    CONF_MAP_RADIUS_KM,
    CONF_MAX_MAP_TRAINS,
    CONF_NAME,
    CONF_STATIC_REFRESH_DAYS,
    CONF_UPDATE_INTERVAL_SECONDS,
    DOMAIN,
)
from custom_components.railradar.coordinator import RailRadarCoordinator
from custom_components.railradar.feed_manager import FeedManager

ENTRY_DATA = {
    CONF_NAME: "Test Bridge",
    CONF_LOCATION: {"latitude": 48.0, "longitude": 11.02, "radius": 150.0},
}
ENTRY_OPTIONS = {
    CONF_HORIZON_MINUTES: 180,
    CONF_LIST_SIZE: 5,
    CONF_APPROACHING_LEAD_MINUTES: 5,
    CONF_MAP_RADIUS_KM: 20.0,
    CONF_MAX_MAP_TRAINS: 10,
    CONF_UPDATE_INTERVAL_SECONDS: 60,
    CONF_STATIC_REFRESH_DAYS: 7,
    CONF_CATEGORIES: ["regional", "sbahn", "long_distance"],
}


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> RailRadarCoordinator:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data


async def test_setup_creates_entities(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """Setup creates the hub device and all expected entities."""
    coordinator = await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert coordinator.data is not None
    assert len(coordinator.data.upcoming) == 3
    assert coordinator.data.rt_ok is True
    assert coordinator.data.next_train is not None
    assert coordinator.data.next_train.trip_key == "rv:T_EXTRA"

    ent_reg = er.async_get(hass)
    entities = er.async_entries_for_config_entry(ent_reg, entry.entry_id)
    unique_ids = {entity.unique_id for entity in entities}
    assert f"{entry.entry_id}_next_train" in unique_ids
    assert f"{entry.entry_id}_upcoming_trains" in unique_ids
    assert f"{entry.entry_id}_data_status" in unique_ids
    assert f"{entry.entry_id}_train_approaching" in unique_ids
    assert f"{entry.entry_id}_passage" in unique_ids
    # Two trains are currently on the move near the point (RE1 twice; ICE has
    # not departed yet).
    geo_ids = {uid for uid in unique_ids if uid.startswith(f"{entry.entry_id}_rv:")}
    assert len(geo_ids) == 2

    # The hub device exists and belongs to this entry.
    from homeassistant.helpers import device_registry as dr

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1
    assert devices[0].name == "Test Bridge"
    assert devices[0].manufacturer == "DELFI / gtfs.de (offene Daten)"

    next_state = hass.states.get("sensor.test_bridge_next_train")
    upcoming_state = hass.states.get("sensor.test_bridge_upcoming_trains")
    approaching_state = hass.states.get("binary_sensor.test_bridge_train_approaching")
    status_state = hass.states.get("sensor.test_bridge_data_status")
    assert next_state is not None
    assert next_state.state == "2026-12-27T07:14:30+00:00"
    assert next_state.attributes["line"] == "RE1"
    assert next_state.attributes["trip_id"] == "rv:T_EXTRA"
    assert next_state.attributes["realtime"] is False

    assert upcoming_state is not None
    assert upcoming_state.state == "3"
    assert len(upcoming_state.attributes["trains"]) == 3
    assert upcoming_state.attributes["total_upcoming"] == 3
    assert upcoming_state.attributes["horizon_minutes"] == 180
    assert upcoming_state.attributes["realtime"] is True
    assert [train["line"] for train in upcoming_state.attributes["trains"]] == [
        "RE1",
        "RE1",
        "ICE 99",
    ]
    # The delayed RE1 is in the list with its delay.
    delayed = [t for t in upcoming_state.attributes["trains"] if t["trip_id"] == "rv:T_RE"][0]
    assert delayed["delay_seconds"] == 100
    assert delayed["realtime"] is True

    assert approaching_state is not None
    assert approaching_state.state == "on"
    assert approaching_state.attributes["line"] == "RE1"

    assert status_state is not None
    assert status_state.state == "realtime"
    assert status_state.attributes["index_trip_count"] == 5
    assert status_state.attributes["map_trains"] == 2
    assert status_state.attributes["realtime_error"] is None

    geo_states = [
        state for state in hass.states.async_all("geo_location") if state.attributes.get("source") == DOMAIN
    ]
    assert len(geo_states) == 2
    for state in geo_states:
        assert state.attributes["gps"] is False
        assert state.attributes["line"] == "RE1"
        assert "latitude" in state.attributes
        assert "longitude" in state.attributes
        assert state.attributes["latitude"] == pytest.approx(48.0, abs=0.01)


async def test_rt_failure_keeps_schedule(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """Realtime failures do not make the integration unavailable."""
    coordinator = await _setup(hass, entry)
    assert coordinator.data.rt_ok is True

    async def _fail_rt(self):
        return None, "GTFS-RT nicht erreichbar: offline"

    with patch.object(RailRadarCoordinator, "_async_fetch_rt", _fail_rt):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert coordinator.last_update_success is True
    assert coordinator.data.rt_ok is False
    assert coordinator.data.rt_error == "GTFS-RT nicht erreichbar: offline"
    # Schedule-only: without RT the cancelled S-Bahn cannot be recognized as
    # cancelled, so all four scheduled trips remain in the list.
    upcoming = hass.states.get("sensor.test_bridge_upcoming_trains")
    assert upcoming is not None
    assert upcoming.state == "4"
    assert upcoming.attributes["realtime"] is False
    assert upcoming.attributes["realtime_error"].startswith("GTFS-RT")
    status = hass.states.get("sensor.test_bridge_data_status")
    assert status is not None
    assert status.state == "schedule_only"

    # Realtime recovers after a reload (the fixture patch is active again).
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    status = hass.states.get("sensor.test_bridge_data_status")
    assert status is not None
    assert status.state == "realtime"


async def test_static_rebuild_failure_keeps_old_index(hass: HomeAssistant, entry, index_mock, frozen_time, caplog) -> None:
    """A failed static refresh keeps the existing index."""
    coordinator = await _setup(hass, entry)

    async def _fail_index(self, *args, **kwargs):
        raise OSError("download failed")

    with patch.object(FeedManager, "async_ensure_index", _fail_index):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert coordinator.last_update_success is True
    assert coordinator.data is not None
    assert len(coordinator.data.upcoming) == 3
    assert "keeping the existing index" in caplog.text


async def test_event_fires_when_train_passed(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """The passage event fires once for a train that just passed."""
    coordinator = await _setup(hass, entry)
    event_state = hass.states.get("event.test_bridge_train_passage")
    assert event_state is not None
    assert event_state.state == "unknown"

    # Advance beyond the EXTRA train's estimated time.
    frozen_time.move_to("2026-12-27T07:15:00+00:00")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    event_state = hass.states.get("event.test_bridge_train_passage")
    assert event_state is not None
    assert event_state.state != "unknown"
    assert event_state.attributes["event_type"] == "passing"
    assert event_state.attributes["line"] == "RE1"
    assert event_state.attributes["trip_id"] == "rv:T_EXTRA"

    # A second refresh does not fire the same passage again.
    old_state = event_state.state
    frozen_time.move_to("2026-12-27T07:15:30+00:00")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    event_state = hass.states.get("event.test_bridge_train_passage")
    assert event_state is not None
    assert event_state.state == old_state


async def test_services(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """Actions refresh data and return passages with validation errors."""
    await _setup(hass, entry)

    response = await hass.services.async_call(
        DOMAIN,
        "get_passages",
        {"config_entry_id": entry.entry_id, "limit": 2},
        blocking=True,
        return_response=True,
    )
    assert response["name"] == "Test Bridge"
    assert response["total_upcoming"] == 3
    assert len(response["trains"]) == 2
    assert response["trains"][0]["trip_id"] == "rv:T_EXTRA"

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "get_passages",
            {"config_entry_id": "missing"},
            blocking=True,
            return_response=True,
        )

    with patch.object(RailRadarCoordinator, "async_request_refresh") as refresh_mock:
        await hass.services.async_call(
            DOMAIN, "refresh", {"config_entry_id": entry.entry_id}, blocking=True
        )
        refresh_mock.assert_awaited_once()
        await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
        assert refresh_mock.await_count == 2


async def test_repair_issue_for_empty_index(hass: HomeAssistant, entry, gtfs_zips, rt_feed, frozen_time, tmp_path) -> None:
    """An index without trains raises a repair issue."""
    from custom_components.railradar.gtfs_static import build_point_index

    # Build an index for a point far away from any track.
    empty_path = tmp_path / "empty.sqlite"
    build_point_index(gtfs_zips, 50.0, 8.0, 100.0, empty_path)

    async def _ensure_empty(self, *args, **kwargs):
        return empty_path

    async def _fetch_rt(self):
        return rt_feed, None

    with (
        patch.object(FeedManager, "async_ensure_index", _ensure_empty),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", _fetch_rt),
    ):
        await _setup(hass, entry)

    issue_id = f"no_trips_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "no_trips"
    assert issue.translation_placeholders == {"name": "Test Bridge", "radius": "150"}
    upcoming = hass.states.get("sensor.test_bridge_upcoming_trains")
    assert upcoming is not None
    assert upcoming.state == "0"
    assert hass.states.get("sensor.test_bridge_next_train").state == "unknown"


async def test_unload_and_remove_cleanup(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """Unloading removes markers; removing the entry removes the index."""
    await _setup(hass, entry)
    geo_before = [
        state for state in hass.states.async_all("geo_location") if state.attributes.get("source") == DOMAIN
    ]
    assert len(geo_before) == 2

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    geo_after = [
        state for state in hass.states.async_all("geo_location") if state.attributes.get("source") == DOMAIN
    ]
    assert geo_after == []
    ent_reg = er.async_get(hass)
    assert [
        entity
        for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        if entity.unique_id.startswith(f"{entry.entry_id}_rv:")
    ] == []

    with patch.object(FeedManager, "async_remove_index") as remove_mock:
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()
        remove_mock.assert_awaited_once_with(entry.entry_id)


async def test_coordinator_update_handles_two_calls(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """A second update keeps newly_passed free of old passages."""
    coordinator = await _setup(hass, entry)
    frozen_time.move_to("2026-12-27T07:15:00+00:00")
    await coordinator.async_refresh()
    assert len(coordinator.data.newly_passed) == 1
    frozen_time.move_to("2026-12-27T07:16:00+00:00")
    await coordinator.async_refresh()
    assert coordinator.data.newly_passed == []


async def test_services_entry_not_loaded(hass: HomeAssistant, entry) -> None:
    """Calling get_passages for an unloaded entry raises a validation error."""
    entry.runtime_data = None
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "get_passages",
            {"config_entry_id": entry.entry_id},
            blocking=True,
            return_response=True,
        )


async def test_services_no_data(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """Calling get_passages before any data exists raises a validation error."""
    coordinator = await _setup(hass, entry)
    saved = coordinator.data
    coordinator.data = None
    try:
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN,
                "get_passages",
                {"config_entry_id": entry.entry_id},
                blocking=True,
                return_response=True,
            )
    finally:
        coordinator.data = saved


async def test_options_reload_listener(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """Saving options reloads the entry through the update listener."""
    await _setup(hass, entry)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_HORIZON_MINUTES: 180,
            CONF_LIST_SIZE: 5,
            CONF_APPROACHING_LEAD_MINUTES: 5,
            CONF_MAP_RADIUS_KM: 20.0,
            CONF_MAX_MAP_TRAINS: 10,
            CONF_UPDATE_INTERVAL_SECONDS: 60,
            CONF_STATIC_REFRESH_DAYS: 7,
            CONF_CATEGORIES: ["regional", "sbahn", "long_distance"],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.test_bridge_upcoming_trains").state == "3"
