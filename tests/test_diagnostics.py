"""Tests for diagnostics downloads."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.railradar.const import DOMAIN
from custom_components.railradar.coordinator import RailRadarCoordinator
from custom_components.railradar.diagnostics import async_get_config_entry_diagnostics
from custom_components.railradar.feed_manager import FeedManager


async def test_diagnostics_with_data(hass: HomeAssistant, entry, index_mock, frozen_time) -> None:
    """Diagnostics contain entry, coordinator and sample data without secrets."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["integration"]["domain"] == DOMAIN
    assert result["entry"]["title"] == "Test Bridge"
    assert result["entry"]["options"]["list_size"] == 5
    assert "DELFI" in result["attribution"]
    coordinator = result["coordinator"]
    assert coordinator["last_update_success"] is True
    assert coordinator["realtime_ok"] is True
    assert coordinator["upcoming_count"] == 3
    assert coordinator["map_train_count"] == 2
    assert coordinator["index"]["trip_count"] == 5
    assert len(coordinator["upcoming_sample"]) == 3
    assert coordinator["upcoming_sample"][0]["line"] == "RE1"
    assert len(coordinator["map_sample"]) == 2
    assert coordinator["map_sample"][0]["gps"] is False


async def test_diagnostics_without_data(hass: HomeAssistant, entry, frozen_time) -> None:
    """Diagnostics work before the coordinator has produced data."""
    coordinator = RailRadarCoordinator(hass, entry, FeedManager(hass))
    entry.runtime_data = coordinator
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert set(result["coordinator"]) == {"last_update_success"}
    assert "upcoming_sample" not in result["coordinator"]
