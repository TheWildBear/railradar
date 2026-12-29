"""RailRadar integration entry point.

Lifecycle overview
------------------
``async_setup``
    Registers the integration-wide actions ``railradar.refresh`` and
    ``railradar.get_passages`` once (Bronze rule ``action-setup``).

``async_setup_entry``
    Creates one shared :class:`FeedManager` in ``hass.data[DOMAIN]``, builds a
    :class:`RailRadarCoordinator` per configured point, prepares the static
    point index (or raises ``ConfigEntryNotReady`` so Home Assistant retries),
    performs the first refresh and forwards the platforms
    ``sensor``, ``binary_sensor``, ``event`` and ``geo_location``.

``_async_update_listener``
    Option changes are applied live to the coordinator (``apply_options``)
    and trigger a refresh, so entities never go unavailable just because a
    setting was saved. Only a changed point (reconfigured data: coordinates,
    radius, name) needs a reload to rebuild the SQLite index; the reconfigure
    flow reloads the entry itself.

``async_unload_entry`` / ``async_remove_entry``
    Unload removes dynamic map markers, cancels repair issues and keeps the
    cached index for a later reload. Removing the entry finally deletes the
    SQLite index. The downloaded static ZIP files and the OpenStation station
    directory stay in ``config/railradar`` so recreating a point is fast.
"""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .const import (
    DOMAIN,
    SERVICE_NAME_GET_PASSAGES,
    SERVICE_NAME_REFRESH,
)
from .coordinator import RailRadarCoordinator
from .feed_manager import FeedManager

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.GEO_LOCATION,
]

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_LIMIT = "limit"

SERVICE_REFRESH_SCHEMA = vol.Schema(
    {vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string}
)
SERVICE_GET_PASSAGES_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_LIMIT): vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
    }
)


def _loaded_entry(hass: HomeAssistant, entry_id: str) -> ConfigEntry:
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_found",
            translation_placeholders={"entry_id": entry_id},
        )
    coordinator: RailRadarCoordinator | None = getattr(entry, "runtime_data", None)
    if entry.state is not ConfigEntryState.LOADED or coordinator is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_loaded",
            translation_placeholders={"entry_id": entry_id},
        )
    return entry


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register integration-wide actions once."""
    hass.data.setdefault(DOMAIN, {})

    async def async_handle_refresh(call: ServiceCall) -> None:
        entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
        if entry_id:
            entries = [_loaded_entry(hass, entry_id)]
        else:
            entries = [
                entry
                for entry in hass.config_entries.async_loaded_entries(DOMAIN)
                if getattr(entry, "runtime_data", None) is not None
            ]
        for entry in entries:
            coordinator: RailRadarCoordinator = entry.runtime_data
            await coordinator.async_request_refresh()

    async def async_handle_get_passages(call: ServiceCall) -> ServiceResponse:
        entry = _loaded_entry(hass, call.data[ATTR_CONFIG_ENTRY_ID])
        coordinator: RailRadarCoordinator = entry.runtime_data
        data = coordinator.data
        if data is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_data",
                translation_placeholders={"entry_id": entry.entry_id},
            )
        limit = int(call.data.get(ATTR_LIMIT, coordinator.list_size))
        return {
            "config_entry_id": entry.entry_id,
            "name": entry.title,
            "updated_at": data.updated_at.isoformat(),
            "total_upcoming": len(data.upcoming),
            "realtime": data.rt_ok,
            "trains": [passage.as_dict() for passage in data.upcoming[:limit]],
        }

    hass.services.async_register(
        DOMAIN,
        SERVICE_NAME_REFRESH,
        async_handle_refresh,
        schema=SERVICE_REFRESH_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_NAME_GET_PASSAGES,
        async_handle_get_passages,
        schema=SERVICE_GET_PASSAGES_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one configured point from a config entry."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    feed_manager: FeedManager | None = domain_data.get("feed_manager")
    if feed_manager is None:
        feed_manager = FeedManager(hass)
        domain_data["feed_manager"] = feed_manager

    coordinator = RailRadarCoordinator(hass, entry, feed_manager)
    await coordinator.async_initial_setup()
    entry.runtime_data = coordinator
    await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Local marker interpolation between data refreshes (no network I/O).
    coordinator.async_start_map_timer()
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply changed options live; reload only when the point itself changed."""
    coordinator: RailRadarCoordinator | None = getattr(entry, "runtime_data", None)
    if coordinator is None or entry.state is not ConfigEntryState.LOADED:
        return
    if coordinator.options_changed_point(entry):
        # The point moved or the radius changed: the corridor index must be
        # rebuilt. The reconfigure flow schedules the reload itself; nothing
        # to do here beyond letting that reload happen.
        return
    coordinator.apply_options(entry)
    # Refresh immediately (bypassing the request-refresh debouncer) so a
    # saved option is visible on the entities right away.
    await coordinator.async_refresh()


def _delete_entry_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Remove all repair issues owned by one config entry."""
    for prefix in ("no_trips", "openboards_auth", "static_refresh"):
        ir.async_delete_issue(hass, DOMAIN, f"{prefix}_{entry_id}")


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry and clean up its dynamic map entities."""
    coordinator: RailRadarCoordinator | None = getattr(entry, "runtime_data", None)
    if coordinator is not None:
        coordinator.async_stop_map_timer()
    domain_data = hass.data.get(DOMAIN, {})
    geo_manager = domain_data.get("geo_managers", {}).pop(entry.entry_id, None)
    if geo_manager is not None:
        await geo_manager.async_stop()
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        _delete_entry_issues(hass, entry.entry_id)
        entry.runtime_data = None
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the cached point index after an entry is deleted."""
    feed_manager: FeedManager | None = hass.data.get(DOMAIN, {}).get("feed_manager")
    if feed_manager is not None:
        await feed_manager.async_remove_index(entry.entry_id)
    _delete_entry_issues(hass, entry.entry_id)
