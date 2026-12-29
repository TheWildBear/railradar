"""Live train positions as geo_location entities for the HA map card.

Home Assistant map cards can either list individual entities or subscribe to
a geolocation *source*. RailRadar uses the second approach: every marker has
``source = "railradar"``, so a dashboard only needs
``geo_location_sources: [railradar]`` and new markers appear automatically.

Entity lifecycle
----------------
* A fixed marker for the configured observation point (bridge, station, ...)
  is created once at setup and stays on the map while the entry is loaded. It
  is independent of train updates and never counts towards ``max_map_trains``.
* The coordinator update listener adds a marker for each entry in
  ``PointData.map_trains``. The coordinator's local map ticker calls the same
  handler between full data refreshes, so markers move smoothly along their
  route without additional network requests.
* Existing markers are updated in place (name, coordinates, attributes) and
  only written when something actually changed (stationary trains cause no
  state updates).
* Markers that left the map radius or finished their trip are removed via
  ``async_remove(force_remove=True)`` and also deleted from the entity
  registry, so no unavailable leftovers accumulate.
* ``async_stop`` removes all markers on unload/removal of the config entry.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from homeassistant.components.geo_location import GeolocationEvent
from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import RailRadarCoordinator
from .geo import haversine_m
from .models import TrainPosition

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the dynamic geolocation platform for one point."""
    coordinator: RailRadarCoordinator = entry.runtime_data
    manager = RailRadarGeoManager(hass, coordinator)
    hass.data.setdefault(DOMAIN, {}).setdefault("geo_managers", {})[
        entry.entry_id
    ] = manager
    await manager.async_start(async_add_entities)


class RailRadarGeoManager:
    """Add, update and remove train markers as the feed changes."""

    def __init__(self, hass: HomeAssistant, coordinator: RailRadarCoordinator) -> None:
        """Initialise the marker manager."""
        self.hass = hass
        self.coordinator = coordinator
        self._entities: dict[str, RailRadarTrainMarker] = {}
        self._point_entity: RailRadarPointMarker | None = None
        self._add_entities: AddEntitiesCallback | None = None
        self._unsub: Callable[[], None] | None = None
        self._unsub_map: Callable[[], None] | None = None
        self._stopped = False

    async def async_start(self, async_add_entities: AddEntitiesCallback) -> None:
        """Start listening for coordinator updates and add the fixed point marker."""
        self._add_entities = async_add_entities
        self._point_entity = RailRadarPointMarker(self.coordinator)
        async_add_entities([self._point_entity])
        self._unsub = self.coordinator.async_add_listener(self._handle_update)
        self._unsub_map = self.coordinator.async_add_map_listener(self._handle_update)
        if self.coordinator.data is not None:
            self._handle_update()

    async def async_stop(self) -> None:
        """Stop listening and remove all markers and registry entries."""
        self._stopped = True
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        if self._unsub_map is not None:
            self._unsub_map()
            self._unsub_map = None
        entities: list[RailRadarTrainMarker | RailRadarPointMarker] = list(
            self._entities.values()
        )
        self._entities.clear()
        if self._point_entity is not None:
            entities.append(self._point_entity)
            self._point_entity = None
        for entity in entities:
            await self._remove_entity(entity)

    async def _remove_entity(
        self, entity: RailRadarTrainMarker | RailRadarPointMarker
    ) -> None:
        entity_id = entity.entity_id
        await entity.async_remove(force_remove=True)
        if entity_id:
            ent_reg = er.async_get(self.hass)
            if ent_reg.async_get(entity_id) is not None:
                ent_reg.async_remove(entity_id)

    @callback
    def _handle_update(self) -> None:
        if self._stopped or self._add_entities is None or self.coordinator.data is None:
            return
        trains: list[TrainPosition] = self.coordinator.data.map_trains
        seen: set[str] = set()
        new_entities: list[RailRadarTrainMarker] = []
        for train in trains:
            key = train.entity_key
            seen.add(key)
            existing = self._entities.get(key)
            if existing is None:
                entity = RailRadarTrainMarker(self.coordinator, train)
                self._entities[key] = entity
                new_entities.append(entity)
            elif existing.update_from_train(train):
                existing.async_write_ha_state()
        if new_entities:
            self._add_entities(new_entities)
        for key in list(self._entities):
            if key in seen:
                continue
            entity = self._entities.pop(key)
            self.hass.async_create_task(self._remove_entity(entity))


class RailRadarPointMarker(GeolocationEvent):
    """The configured observation point, shown permanently on the map."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_source = DOMAIN
    _attr_unit_of_measurement = UnitOfLength.KILOMETERS

    def __init__(self, coordinator: RailRadarCoordinator) -> None:
        """Initialise the fixed marker from the config entry point."""
        self.coordinator = coordinator
        self._attr_unique_id = f"{coordinator.entry.entry_id}_point"
        self._attr_name = f"{coordinator.entry.title} (Punkt)"
        self._attr_latitude = coordinator.latitude
        self._attr_longitude = coordinator.longitude
        home_lat = coordinator.hass.config.latitude
        home_lon = coordinator.hass.config.longitude
        self._attr_distance = round(
            haversine_m(
                home_lat, home_lon, coordinator.latitude, coordinator.longitude
            )
            / 1000.0,
            2,
        )
        self._attr_extra_state_attributes = {
            "marker_type": "point",
            "radius": coordinator.radius,
            "gps": False,
        }


class RailRadarTrainMarker(GeolocationEvent):
    """A train that will pass the configured point, shown on the map."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_source = DOMAIN
    _attr_unit_of_measurement = UnitOfLength.KILOMETERS

    def __init__(
        self, coordinator: RailRadarCoordinator, train: TrainPosition
    ) -> None:
        """Initialise the marker."""
        self.coordinator = coordinator
        self._attr_unique_id = (
            f"{coordinator.entry.entry_id}_{train.entity_key}"
        )
        self._train: TrainPosition = train
        self._attr_name = f"{train.passage.line} → {train.passage.destination}"
        self.update_from_train(train)

    def update_from_train(self, train: TrainPosition) -> bool:
        """Copy a new position and attributes; return True when anything changed."""
        name = f"{train.passage.line} → {train.passage.destination}"
        home_lat = self.coordinator.hass.config.latitude
        home_lon = self.coordinator.hass.config.longitude
        distance = round(
            haversine_m(home_lat, home_lon, train.latitude, train.longitude) / 1000.0,
            2,
        )
        attrs = train.as_attributes()
        attrs.pop("latitude", None)
        attrs.pop("longitude", None)
        changed = (
            self._attr_name != name
            or self._attr_latitude != train.latitude
            or self._attr_longitude != train.longitude
            or self._attr_distance != distance
            or self._attr_extra_state_attributes != attrs
        )
        self._train = train
        self._attr_name = name
        self._attr_latitude = train.latitude
        self._attr_longitude = train.longitude
        self._attr_distance = distance
        self._attr_extra_state_attributes = attrs
        return changed
