"""Binary sensor for an approaching train.

The sensor is ``on`` from the configured lead time before the next train's
estimated passage until shortly after it. It carries the next train's details
as attributes so notification actions and templates do not need a second
entity lookup.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import RailRadarCoordinator
from .entity import RailRadarEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the approaching-train binary sensor."""
    coordinator: RailRadarCoordinator = entry.runtime_data
    async_add_entities([RailRadarApproachingSensor(coordinator)])


class RailRadarApproachingSensor(RailRadarEntity, BinarySensorEntity):
    """On while the next train is within the configured lead time."""

    _attr_translation_key = "train_approaching"
    _attr_icon = "mdi:train-variant"

    def __init__(self, coordinator: RailRadarCoordinator) -> None:
        """Initialise the binary sensor."""
        super().__init__(coordinator, "train_approaching")

    @property
    def is_on(self) -> bool:
        """Return True if the next train is due within the lead time."""
        next_train = self.coordinator.data.next_train
        if next_train is None:
            return False
        now = dt_util.utcnow()
        lead = timedelta(minutes=self.coordinator.approaching_lead_minutes)
        return now - timedelta(seconds=60) <= next_train.estimated <= now + lead

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return details of the next train and the configured lead time."""
        next_train = self.coordinator.data.next_train
        attrs: dict[str, Any] = {
            "lead_minutes": self.coordinator.approaching_lead_minutes,
        }
        if next_train is not None:
            attrs.update(next_train.as_dict())
        return attrs
