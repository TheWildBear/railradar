"""Sensors for RailRadar.

* ``next_train`` - timestamp of the next train plus its full details as
  attributes (used by dashboards and automations).
* ``upcoming_trains`` - count within the look-ahead window; the ``trains``
  attribute holds the configured number of next trains for dashboards and
  ``recently_passed`` keeps trains visible for a few minutes after their
  estimated passage (so a train that just rolled by is still identifiable).
* ``data_status`` - diagnostic sensor showing ``realtime``/``schedule_only``
  and how many upcoming trains came from OpenBoards, from the GTFS-RT gap
  filler, plus feed age and index metadata.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import ATTR_TOTAL_UPCOMING, ATTR_TRAINS, ATTR_UPDATED_AT
from .coordinator import RailRadarCoordinator
from .entity import RailRadarEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RailRadar sensors."""
    coordinator: RailRadarCoordinator = entry.runtime_data
    async_add_entities(
        [
            RailRadarNextTrainSensor(coordinator),
            RailRadarUpcomingSensor(coordinator),
            RailRadarStatusSensor(coordinator),
        ]
    )


class RailRadarNextTrainSensor(RailRadarEntity, SensorEntity):
    """Timestamp of the next train passing the point."""

    _attr_translation_key = "next_train"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:train"

    def __init__(self, coordinator: RailRadarCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, "next_train")

    @property
    def native_value(self) -> datetime | None:
        """Return the estimated passing time of the next train."""
        next_train = self.coordinator.data.next_train
        return next_train.estimated if next_train is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return details about the next train."""
        next_train = self.coordinator.data.next_train
        if next_train is None:
            return {"updated_at": self.coordinator.data.updated_at.isoformat()}
        return next_train.as_dict()


class RailRadarUpcomingSensor(RailRadarEntity, SensorEntity):
    """Number of upcoming trains and a configurable list of the next ones."""

    _attr_translation_key = "upcoming_trains"
    _attr_icon = "mdi:train-car"

    def __init__(self, coordinator: RailRadarCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, "upcoming_trains")

    @property
    def native_value(self) -> StateType:
        """Return the number of upcoming trains within the horizon."""
        return len(self.coordinator.data.upcoming)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the next trains as a compact list."""
        data = self.coordinator.data
        shown = data.upcoming[: self.coordinator.list_size]
        recent = data.recently_passed[-self.coordinator.list_size :]
        return {
            ATTR_TRAINS: [passage.as_dict() for passage in shown],
            ATTR_TOTAL_UPCOMING: len(data.upcoming),
            "recently_passed": [passage.as_dict() for passage in recent],
            "recently_passed_total": len(data.recently_passed),
            "recently_passed_minutes": self.coordinator.recently_passed_minutes,
            ATTR_UPDATED_AT: data.updated_at.isoformat(),
            "list_size": self.coordinator.list_size,
            "horizon_minutes": self.coordinator.horizon_minutes,
            "realtime": data.rt_ok,
            "realtime_error": data.rt_error,
        }


class RailRadarStatusSensor(RailRadarEntity, SensorEntity):
    """Diagnostic information about data freshness and the static index."""

    _attr_translation_key = "data_status"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:database-check"

    def __init__(self, coordinator: RailRadarCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, "data_status")

    @property
    def native_value(self) -> str:
        """Return ``realtime`` or ``schedule_only``."""
        return "realtime" if self.coordinator.data.rt_ok else "schedule_only"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return diagnostic metadata (no secrets are stored)."""
        data = self.coordinator.data
        meta = data.index_meta
        return {
            "realtime_error": data.rt_error,
            "realtime_source": data.rt_source,
            "openboards_matched": data.openboards_matched,
            "gtfs_fill_matched": data.gtfs_fill_matched,
            "gtfs_fill_age_seconds": data.gtfs_fill_age_seconds,
            "realtime_timestamp": data.rt_timestamp,
            "updated_at": data.updated_at.isoformat(),
            "static_feed_version": meta.feed_version,
            "index_built_at": datetime.fromtimestamp(
                meta.built_at
            ).astimezone().isoformat(),
            "index_trip_count": meta.trip_count,
            "index_shape_count": meta.shape_count,
            "upcoming_total": len(data.upcoming),
            "recently_passed_total": len(data.recently_passed),
            "recently_passed_minutes": self.coordinator.recently_passed_minutes,
            "map_passed_minutes": self.coordinator.map_passed_minutes,
            "map_update_seconds": self.coordinator.map_update_seconds,
            "map_trains": len(data.map_trains),
            "category_filter": sorted(self.coordinator.categories),
        }
