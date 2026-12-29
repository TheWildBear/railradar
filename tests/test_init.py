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
    CONF_MAP_PASSED_MINUTES,
    CONF_MAP_RADIUS_KM,
    CONF_MAP_UPDATE_SECONDS,
    CONF_MAX_MAP_TRAINS,
    CONF_NAME,
    CONF_RECENTLY_PASSED_MINUTES,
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
    assert f"{entry.entry_id}_point" in unique_ids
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
        state
        for state in hass.states.async_all("geo_location")
        if state.attributes.get("source") == DOMAIN
        and state.attributes.get("marker_type") != "point"
    ]
    assert len(geo_states) == 2
    for state in geo_states:
        assert state.attributes["gps"] is False
        assert state.attributes["line"] == "RE1"
        assert "latitude" in state.attributes
        assert "longitude" in state.attributes
        assert state.attributes["latitude"] == pytest.approx(48.0, abs=0.01)

    point_state = hass.states.get("geo_location.test_bridge_punkt")
    assert point_state is not None
    assert point_state.attributes["source"] == DOMAIN
    assert point_state.attributes["marker_type"] == "point"
    assert point_state.attributes["radius"] == 150.0
    assert point_state.attributes["gps"] is False
    assert point_state.attributes["latitude"] == pytest.approx(48.0)
    assert point_state.attributes["longitude"] == pytest.approx(11.02)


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
    issue_id = f"static_refresh_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "static_refresh_failed"
    assert issue.translation_placeholders == {
        "name": "Test Bridge",
        "error": "download failed",
    }

    # The next successful refresh clears the repair issue.
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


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
    coordinator = await _setup(hass, entry)
    assert coordinator._map_unsub is not None
    geo_before = [
        state for state in hass.states.async_all("geo_location") if state.attributes.get("source") == DOMAIN
    ]
    assert len(geo_before) == 3

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert coordinator._map_unsub is None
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
        or entity.unique_id == f"{entry.entry_id}_point"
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


async def test_recently_passed_window_in_sensor(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """A train that just passed stays visible in the recently_passed list."""
    coordinator = await _setup(hass, entry)
    upcoming = hass.states.get("sensor.test_bridge_upcoming_trains")
    assert upcoming is not None
    assert upcoming.attributes["recently_passed"] == []
    assert upcoming.attributes["recently_passed_total"] == 0
    assert upcoming.attributes["recently_passed_minutes"] == 3

    # 07:16:00 UTC: EXTRA passed at 07:14:30 (90 s ago), RE1 is next.
    frozen_time.move_to("2026-12-27T07:16:00+00:00")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    upcoming = hass.states.get("sensor.test_bridge_upcoming_trains")
    next_state = hass.states.get("sensor.test_bridge_next_train")
    assert upcoming is not None and next_state is not None
    assert upcoming.state == "2"
    assert [t["line"] for t in upcoming.attributes["trains"]] == ["RE1", "ICE 99"]
    recent = upcoming.attributes["recently_passed"]
    assert len(recent) == 1
    assert recent[0]["trip_id"] == "rv:T_EXTRA"
    assert recent[0]["passed"] is True
    assert upcoming.attributes["recently_passed_total"] == 1
    assert next_state.attributes["trip_id"] == "rv:T_RE"
    status = hass.states.get("sensor.test_bridge_data_status")
    assert status is not None
    assert status.attributes["recently_passed_total"] == 1
    assert status.attributes["upcoming_total"] == 2


async def test_recently_passed_zero_disables_window(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """With 0 minutes the recently_passed list is empty and trains disappear after 30 s."""
    coordinator = await _setup(hass, entry)
    coordinator.recently_passed_minutes = 0
    frozen_time.move_to("2026-12-27T07:16:00+00:00")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    upcoming = hass.states.get("sensor.test_bridge_upcoming_trains")
    assert upcoming is not None
    assert upcoming.attributes["recently_passed"] == []
    assert upcoming.state == "2"


async def test_options_applied_live_without_reload(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """Saving options updates the coordinator live instead of reloading."""
    from unittest.mock import AsyncMock

    coordinator = await _setup(hass, entry)
    entity_id = "sensor.test_bridge_upcoming_trains"
    before = hass.states.get(entity_id)
    assert before is not None

    with patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload_mock:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_HORIZON_MINUTES: 180.0,
                CONF_LIST_SIZE: 1.0,
                CONF_APPROACHING_LEAD_MINUTES: 5.0,
                CONF_RECENTLY_PASSED_MINUTES: 4.0,
                CONF_MAP_PASSED_MINUTES: 25.0,
                CONF_MAP_RADIUS_KM: 20.0,
                CONF_MAX_MAP_TRAINS: 10.0,
                CONF_UPDATE_INTERVAL_SECONDS: 90.0,
                CONF_STATIC_REFRESH_DAYS: 7.0,
                CONF_CATEGORIES: ["regional", "sbahn", "long_distance"],
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        reload_mock.assert_not_awaited()

    assert entry.state is ConfigEntryState.LOADED
    coordinator = entry.runtime_data
    assert coordinator.list_size == 1
    assert coordinator.recently_passed_minutes == 4
    assert coordinator.map_passed_minutes == 25
    assert coordinator.update_interval.total_seconds() == 90
    state = hass.states.get(entity_id)
    assert state is not None
    # The entity kept its identity and was updated in place.
    assert state.attributes.get("friendly_name") == before.attributes.get("friendly_name")
    assert len(state.attributes["trains"]) == 1
    assert state.attributes["recently_passed_minutes"] == 4
    status = hass.states.get("sensor.test_bridge_data_status")
    assert status is not None and status.attributes["map_passed_minutes"] == 25

    # Changing categories live removes long-distance trains without a reload.
    with patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload_mock:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_HORIZON_MINUTES: 180.0,
                CONF_LIST_SIZE: 5.0,
                CONF_APPROACHING_LEAD_MINUTES: 5.0,
                CONF_RECENTLY_PASSED_MINUTES: 4.0,
                CONF_MAP_RADIUS_KM: 20.0,
                CONF_MAX_MAP_TRAINS: 10.0,
                CONF_UPDATE_INTERVAL_SECONDS: 90.0,
                CONF_STATIC_REFRESH_DAYS: 7.0,
                CONF_CATEGORIES: ["regional"],
            },
        )
        await hass.async_block_till_done()
        reload_mock.assert_not_awaited()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2"
    assert [t["line"] for t in state.attributes["trains"]] == ["RE1", "RE1"]


async def test_point_change_is_detected(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """A changed point/radius is detected so only that path reloads."""
    coordinator = await _setup(hass, entry)
    assert coordinator.options_changed_point(entry) is False
    original_data = dict(entry.data)
    hass.config_entries.async_update_entry(
        entry,
        data={**entry.data, "location": {"latitude": 48.1, "longitude": 11.1, "radius": 200.0}},
    )
    try:
        assert coordinator.options_changed_point(entry) is True
    finally:
        hass.config_entries.async_update_entry(entry, data=original_data)


def _map_states(hass: HomeAssistant) -> dict[str, object]:
    """Return RailRadar train geo_location states keyed by trip_id."""
    return {
        state.attributes.get("trip_id"): state
        for state in hass.states.async_all("geo_location")
        if state.attributes.get("source") == DOMAIN
        and state.attributes.get("marker_type") != "point"
    }


async def test_passed_train_keeps_map_marker(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """A train that just passed stays on the map with passed=True and status passed."""
    coordinator = await _setup(hass, entry)
    markers = _map_states(hass)
    assert set(markers) == {"rv:T_RE", "rv:T_EXTRA"}
    assert markers["rv:T_EXTRA"].attributes["passed"] is False

    # 07:16:00 UTC: EXTRA passed at 07:14:30 (90 s ago), RE1 is 10 s ahead.
    frozen_time.move_to("2026-12-27T07:16:00+00:00")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    markers = _map_states(hass)
    assert "rv:T_EXTRA" in markers
    passed = markers["rv:T_EXTRA"]
    assert passed.attributes["passed"] is True
    assert passed.attributes["train_status"] == "passed"
    assert passed.attributes["line"] == "RE1"
    assert passed.attributes["passed"] is True
    # The upcoming train is still there.
    assert markers["rv:T_RE"].attributes["passed"] is False
    assert markers["rv:T_RE"].attributes["train_status"] in {"en_route", "approaching"}

    # The recently passed list still contains the train at this time.
    upcoming = hass.states.get("sensor.test_bridge_upcoming_trains")
    assert upcoming is not None
    assert upcoming.attributes["recently_passed_total"] == 1


async def test_map_window_longer_than_recent_list(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """The map keeps passed trains visible after they left the recent list."""
    coordinator = await _setup(hass, entry)
    assert coordinator.map_passed_minutes == 10
    # 07:18:30 UTC: EXTRA passed 4 minutes ago (list window is 3 min).
    frozen_time.move_to("2026-12-27T07:18:30+00:00")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    upcoming = hass.states.get("sensor.test_bridge_upcoming_trains")
    assert upcoming is not None
    # RE1 (07:16:10) is still inside the 3 minute list window, EXTRA (07:14:30)
    # is already gone from the list but stays on the map.
    recent_ids = [t["trip_id"] for t in upcoming.attributes["recently_passed"]]
    assert "rv:T_EXTRA" not in recent_ids
    assert "rv:T_RE" in recent_ids
    markers = _map_states(hass)
    assert "rv:T_EXTRA" in markers
    assert markers["rv:T_EXTRA"].attributes["passed"] is True
    assert markers["rv:T_EXTRA"].attributes["train_status"] == "passed"

    # With the map window disabled, the passed marker disappears while the
    # train remains in the corridor's past window.
    coordinator.map_passed_minutes = 0
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    markers = _map_states(hass)
    assert "rv:T_EXTRA" not in markers
    status = hass.states.get("sensor.test_bridge_data_status")
    assert status is not None
    assert status.attributes["map_passed_minutes"] == 0


async def test_map_marker_ends_at_destination(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """A passed train leaves the map once it arrives at its destination."""
    coordinator = await _setup(hass, entry)
    # EXTRA arrives at Delta at 08:29 local = 07:29 UTC. After that no marker,
    # even with a 30 minute map window.
    coordinator.map_passed_minutes = 30
    frozen_time.move_to("2026-12-27T07:30:00+00:00")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    markers = _map_states(hass)
    assert "rv:T_EXTRA" not in markers


async def _fire_tick(hass: HomeAssistant, frozen_time, when: str) -> None:
    """Advance the frozen clock and fire due HA interval timers.

    The freezegun clock provides the callback's ``utcnow()``; the firing
    timestamp is slightly in the future so asyncio timers scheduled with
    ``loop.time()`` (which freezegun does not advance) are considered due.
    """
    from datetime import datetime, timedelta

    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    frozen_time.move_to(when)
    async_fire_time_changed(
        hass, datetime.fromisoformat(when) + timedelta(seconds=1)
    )
    # The interval listener runs the tick as a background task; wait for it
    # and for its executor job.
    await hass.async_block_till_done(wait_background_tasks=True)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_point_marker_stays_on_map(
    hass: HomeAssistant, entry, index_mock, frozen_time
) -> None:
    """The configured point is a permanent marker independent of train updates."""
    await _setup(hass, entry)
    state = hass.states.get("geo_location.test_bridge_punkt")
    assert state is not None
    assert state.attributes["source"] == DOMAIN
    assert state.attributes["marker_type"] == "point"
    assert state.attributes["radius"] == 150.0
    assert state.attributes["latitude"] == pytest.approx(48.0)
    assert state.attributes["longitude"] == pytest.approx(11.02)
    assert state.attributes["friendly_name"] == "Test Bridge (Punkt)"
    ent_reg = er.async_get(hass)
    entity = ent_reg.async_get("geo_location.test_bridge_punkt")
    assert entity is not None
    assert entity.unique_id == f"{entry.entry_id}_point"

    # Neither refreshes nor map ticks rewrite the stationary point marker.
    last_changed = state.last_changed
    coordinator = entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    await _fire_tick(hass, frozen_time, "2026-12-27T07:10:40+00:00")
    still = hass.states.get("geo_location.test_bridge_punkt")
    assert still is not None
    assert still.last_changed == last_changed

    # Turning off the train map (radius 0) removes train markers only.
    coordinator.map_radius_km = 0.0
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _map_states(hass) == {}
    remaining = hass.states.get("geo_location.test_bridge_punkt")
    assert remaining is not None
    assert remaining.attributes["marker_type"] == "point"


async def test_map_tick_moves_markers_without_data_refresh(
    hass: HomeAssistant, entry, index_mock, frozen_time
) -> None:
    """The local map tick updates marker positions without touching sensors or network."""
    coordinator = await _setup(hass, entry)
    assert coordinator.map_update_seconds == 10
    assert coordinator._map_unsub is not None

    marker_entity_id = next(
        state.entity_id
        for state in hass.states.async_all("geo_location")
        if state.attributes.get("source") == DOMAIN
        and state.attributes.get("trip_id") == "rv:T_RE"
    )
    before = hass.states.get(marker_entity_id)
    assert before is not None
    sensor_before = hass.states.get("sensor.test_bridge_upcoming_trains")
    updated_at = coordinator.data.updated_at
    fetch_calls = 0

    async def counted_rt(self):
        nonlocal fetch_calls
        fetch_calls += 1
        return coordinator._rt_feed, None

    with patch.object(RailRadarCoordinator, "_async_fetch_rt", counted_rt):
        # T_RE dwells at B until 08:10:20 local (07:10:20 UTC); use a time
        # while it is actually moving between B and C.
        await _fire_tick(hass, frozen_time, "2026-12-27T07:10:40+00:00")
        after = hass.states.get(marker_entity_id)
        assert after is not None
        # No network fetch and no full coordinator refresh happened.
        assert fetch_calls == 0
        assert coordinator.data.updated_at == updated_at
        sensor_after = hass.states.get("sensor.test_bridge_upcoming_trains")
        assert sensor_after is not None
        assert sensor_after.last_updated == sensor_before.last_updated
        # The marker entity kept its ID and moved along the route.
        assert after.entity_id == before.entity_id
        assert after.attributes["latitude"] != before.attributes["latitude"] or (
            after.attributes["longitude"] != before.attributes["longitude"]
        )
        assert after.attributes["gps"] is False
        first_lat = after.attributes["latitude"]
        first_lon = after.attributes["longitude"]

        await _fire_tick(hass, frozen_time, "2026-12-27T07:10:50+00:00")
        second = hass.states.get(marker_entity_id)
        assert second is not None
        assert (second.attributes["latitude"], second.attributes["longitude"]) != (
            first_lat,
            first_lon,
        )
        assert fetch_calls == 0
        assert coordinator.data.updated_at == updated_at
        # Still exactly the same number of markers (no duplicates).
        markers = [
            state
            for state in hass.states.async_all("geo_location")
            if state.attributes.get("source") == DOMAIN
        ]
        assert len(markers) == 3


async def test_map_tick_option_zero_and_reschedule(
    hass: HomeAssistant, entry, index_mock, frozen_time
) -> None:
    """Map update interval can be disabled and changed live without reload."""
    from unittest.mock import AsyncMock

    coordinator = await _setup(hass, entry)
    marker_entity_id = next(
        state.entity_id
        for state in hass.states.async_all("geo_location")
        if state.attributes.get("source") == DOMAIN
        and state.attributes.get("trip_id") == "rv:T_RE"
    )
    base_options = {
        CONF_HORIZON_MINUTES: 180.0,
        CONF_LIST_SIZE: 5.0,
        CONF_APPROACHING_LEAD_MINUTES: 5.0,
        CONF_RECENTLY_PASSED_MINUTES: 3.0,
        CONF_MAP_PASSED_MINUTES: 10.0,
        CONF_MAP_UPDATE_SECONDS: 10.0,
        CONF_MAP_RADIUS_KM: 20.0,
        CONF_MAX_MAP_TRAINS: 10.0,
        CONF_UPDATE_INTERVAL_SECONDS: 60.0,
        CONF_STATIC_REFRESH_DAYS: 7.0,
        CONF_CATEGORIES: ["regional", "sbahn", "long_distance"],
    }
    with patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload_mock:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {**base_options, CONF_MAP_UPDATE_SECONDS: 0.0}
        )
        await hass.async_block_till_done()
        reload_mock.assert_not_awaited()
    assert coordinator.map_update_seconds == 0
    assert coordinator._map_unsub is None

    before = hass.states.get(marker_entity_id)
    assert before is not None
    await _fire_tick(hass, frozen_time, "2026-12-27T07:10:40+00:00")
    still = hass.states.get(marker_entity_id)
    assert still is not None
    assert (still.attributes["latitude"], still.attributes["longitude"]) == (
        before.attributes["latitude"],
        before.attributes["longitude"],
    )

    # Re-enable with a 5 second interval: the timer is rescheduled live.
    with patch.object(hass.config_entries, "async_reload", AsyncMock()):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {**base_options, CONF_MAP_UPDATE_SECONDS: 5.0}
        )
        await hass.async_block_till_done()
    assert coordinator.map_update_seconds == 5
    assert coordinator._map_unsub is not None
    await _fire_tick(hass, frozen_time, "2026-12-27T07:10:50+00:00")
    moved = hass.states.get(marker_entity_id)
    assert moved is not None
    assert (moved.attributes["latitude"], moved.attributes["longitude"]) != (
        still.attributes["latitude"],
        still.attributes["longitude"],
    )


async def test_map_tick_skips_unchanged_markers(
    hass: HomeAssistant, entry, index_mock, frozen_time
) -> None:
    """A stationary marker is not rewritten by map ticks."""
    await _setup(hass, entry)
    manager = hass.data[DOMAIN]["geo_managers"][entry.entry_id]
    marker = next(
        entity
        for entity in manager._entities.values()
        if entity._train.passage.trip_key == "rv:T_RE"
    )
    assert marker.update_from_train(marker._train) is False
    changed = marker._train
    from dataclasses import replace as dc_replace

    moved = dc_replace(
        changed,
        passage=changed.passage,
        latitude=changed.latitude + 0.0001,
    )
    assert marker.update_from_train(moved) is True
    assert marker.update_from_train(moved) is False
