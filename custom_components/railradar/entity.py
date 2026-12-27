"""Shared base entity and device description for static RailRadar entities.

All static entities belong to one service device per configured point, use
``has_entity_name`` and stable unique IDs derived from the config entry ID, and
rely on the coordinator for availability and state updates.
"""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, GTFS_SOURCE_URL, VERSION
from .coordinator import RailRadarCoordinator


def device_info(entry_id: str, title: str) -> DeviceInfo:
    """Return the service device describing one configured point."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        name=title,
        manufacturer="DELFI / gtfs.de (offene Daten)",
        model="Streckenpunkt",
        entry_type=DeviceEntryType.SERVICE,
        sw_version=VERSION,
        configuration_url=GTFS_SOURCE_URL,
    )


class RailRadarEntity(CoordinatorEntity[RailRadarCoordinator]):
    """Base class for static RailRadar entities."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: RailRadarCoordinator, key: str) -> None:
        """Initialise the entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_device_info = device_info(
            coordinator.entry.entry_id, coordinator.entry.title
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()

