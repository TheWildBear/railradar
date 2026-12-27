"""Event entity fired when a train passes the configured point.

The coordinator computes ``newly_passed`` as passages whose estimated time
lies between the previous and the current update. This entity turns each of
them into a ``passing`` event with the compact train attributes, which makes
automations independent of entity-id naming.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import RailRadarCoordinator
from .entity import RailRadarEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the passage event entity."""
    coordinator: RailRadarCoordinator = entry.runtime_data
    async_add_entities([RailRadarPassageEvent(coordinator)])


class RailRadarPassageEvent(RailRadarEntity, EventEntity):
    """Fires ``passing`` when a train is estimated to pass the point."""

    _attr_translation_key = "passage"
    _attr_event_types = ["passing"]  # noqa: RUF012

    def __init__(self, coordinator: RailRadarCoordinator) -> None:
        """Initialise the event entity."""
        super().__init__(coordinator, "passage")

    @callback
    def _handle_coordinator_update(self) -> None:
        """Trigger one event for each train that just passed."""
        for passage in self.coordinator.data.newly_passed:
            self._trigger_event("passing", passage.as_dict())
        super()._handle_coordinator_update()
