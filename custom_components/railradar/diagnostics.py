"""Diagnostics download for RailRadar.

The download contains the entry data/options (with the OpenBoards API key
redacted), coordinator health, static index metadata, the current realtime
source counters and small samples of upcoming trains/map markers. No other
secrets exist in this integration.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_OPENBOARDS_API_KEY,
    DATA_ATTRIBUTION,
    DOMAIN,
    VERSION,
)
from .coordinator import RailRadarCoordinator


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return non-sensitive diagnostic information for a config entry."""
    coordinator: RailRadarCoordinator = entry.runtime_data
    data = coordinator.data
    options = dict(entry.options)
    if options.get(CONF_OPENBOARDS_API_KEY):
        options[CONF_OPENBOARDS_API_KEY] = "**REDACTED**"
    result: dict[str, Any] = {
        "integration": {"domain": DOMAIN, "version": VERSION},
        "entry": {
            "title": entry.title,
            "data": dict(entry.data),
            "options": options,
            "state": str(entry.state),
        },
        "attribution": DATA_ATTRIBUTION,
    }
    if data is None:
        result["coordinator"] = {"last_update_success": coordinator.last_update_success}
        return result
    meta = data.index_meta
    result["coordinator"] = {
        "last_update_success": coordinator.last_update_success,
        "updated_at": data.updated_at.isoformat(),
        "realtime_ok": data.rt_ok,
        "realtime_timestamp": data.rt_timestamp,
        "realtime_error": data.rt_error,
        "realtime_source": data.rt_source,
        "openboards_matched": data.openboards_matched,
        "gtfs_fill_matched": data.gtfs_fill_matched,
        "gtfs_fill_age_seconds": data.gtfs_fill_age_seconds,
        "upcoming_count": len(data.upcoming),
        "recently_passed_count": len(data.recently_passed),
        "map_train_count": len(data.map_trains),
        "index": {
            "built_at": meta.built_at,
            "feed_version": meta.feed_version,
            "trip_count": meta.trip_count,
            "shape_count": meta.shape_count,
            "source": meta.source,
        },
        "upcoming_sample": [
            passage.as_dict() for passage in data.upcoming[:10]
        ],
        "recently_passed_sample": [
            passage.as_dict() for passage in data.recently_passed[-5:]
        ],
        "map_sample": [
            train.as_attributes() for train in data.map_trains[:5]
        ],
    }
    return result
