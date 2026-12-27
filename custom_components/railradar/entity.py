"""Base entities for RailRadar."""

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

