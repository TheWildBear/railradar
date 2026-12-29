"""Central constants, defaults and tunables for RailRadar.

Keeping every string literal and numeric limit here makes the configuration
schema, coordinator, diagnostics and tests agree on the same values.

Config entry layout
-------------------
``entry.data``
    The fixed identity of a point: ``name`` and ``location`` (latitude,
    longitude, detection radius in metres). Changed by the reconfigure flow;
    a moved point rebuilds its SQLite index.

``entry.options``
    Behavioural settings changed in the options flow: horizon, list size,
    approaching lead time, map radius/count, refresh intervals, category
    filter and the live data source including optional DB OpenBoards
    credentials. Sensitive credentials are stored here too, but redacted in
    diagnostics.

Live modes
----------
``hybrid``      OpenBoards primary + GTFS-RT gap filler at a slower cadence.
``auto``        OpenBoards with GTFS-RT fallback, never both in parallel.
``openboards``  DB OpenBoards only; failures leave schedule-only data.
``gtfs_rt``     Free DELFI/gtfs.de feed only; credentials are ignored.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "railradar"
NAME: Final = "RailRadar"
VERSION: Final = "0.6.0"

# Data sources (all public, no API key required).
GTFS_FEEDS: Final = {
    "fv": {
        "name": "Schienenfernverkehr Deutschland (mit shapes.txt)",
        "url": "https://download.gtfs.de/germany/fv_free/latest-shapes.zip",
        "cache_name": "fv_shapes.zip",
    },
    "rv": {
        "name": "Schienenregionalverkehr Deutschland (mit shapes.txt)",
        "url": "https://download.gtfs.de/germany/rv_free/latest-shapes.zip",
        "cache_name": "rv_shapes.zip",
    },
}
GTFS_REALTIME_URL: Final = "https://realtime.gtfs.de/realtime-free.pb"
GTFS_SOURCE_URL: Final = "https://gtfs.de/de/feeds/"
OPENSTATION_NETEX_URL: Final = "https://bahnhof.de/daten/netex"
OPENBOARDS_BASE_URL: Final = (
    "https://apis.deutschebahn.com/db-api-marketplace/apis/open-boards/v1"
)
STATION_MAP_MAX_AGE_DAYS: Final = 30

# Live data source selection.
CONF_LIVE_MODE: Final = "live_mode"
CONF_OPENBOARDS_API_KEY: Final = "openboards_api_key"
CONF_OPENBOARDS_CLIENT_ID: Final = "openboards_client_id"
CONF_OPENBOARDS_FALLBACK: Final = "openboards_fallback"
CONF_GTFS_FILL_INTERVAL_SECONDS: Final = "gtfs_fill_interval_seconds"
CONF_CLEAR_OPENBOARDS: Final = "clear_openboards_credentials"
LIVE_MODE_HYBRID: Final = "hybrid"
LIVE_MODE_AUTO: Final = "auto"
LIVE_MODE_OPENBOARDS: Final = "openboards"
LIVE_MODE_GTFS_RT: Final = "gtfs_rt"
ALL_LIVE_MODES: Final = (
    LIVE_MODE_HYBRID,
    LIVE_MODE_AUTO,
    LIVE_MODE_OPENBOARDS,
    LIVE_MODE_GTFS_RT,
)
DEFAULT_LIVE_MODE: Final = LIVE_MODE_HYBRID
DEFAULT_OPENBOARDS_FALLBACK: Final = True
DEFAULT_GTFS_FILL_INTERVAL_SECONDS: Final = 180
MIN_GTFS_FILL_INTERVAL_SECONDS: Final = 60
MAX_GTFS_FILL_INTERVAL_SECONDS: Final = 600

# Configuration keys stored in ConfigEntry.data.
CONF_NAME: Final = "name"
CONF_LOCATION: Final = "location"
CONF_LATITUDE: Final = "latitude"
CONF_LONGITUDE: Final = "longitude"
CONF_RADIUS: Final = "radius"

# Options (and defaults).
CONF_HORIZON_MINUTES: Final = "horizon_minutes"
CONF_LIST_SIZE: Final = "list_size"
CONF_MAP_RADIUS_KM: Final = "map_radius_km"
CONF_MAX_MAP_TRAINS: Final = "max_map_trains"
CONF_APPROACHING_LEAD_MINUTES: Final = "approaching_lead_minutes"
CONF_RECENTLY_PASSED_MINUTES: Final = "recently_passed_minutes"
CONF_MAP_PASSED_MINUTES: Final = "map_passed_minutes"
CONF_MAP_UPDATE_SECONDS: Final = "map_update_seconds"
CONF_UPDATE_INTERVAL_SECONDS: Final = "update_interval_seconds"
CONF_STATIC_REFRESH_DAYS: Final = "static_refresh_days"
CONF_CATEGORIES: Final = "categories"

DEFAULT_RADIUS_M: Final = 150.0
DEFAULT_HORIZON_MINUTES: Final = 120
DEFAULT_LIST_SIZE: Final = 5
DEFAULT_MAP_RADIUS_KM: Final = 20.0
DEFAULT_MAX_MAP_TRAINS: Final = 30
DEFAULT_APPROACHING_LEAD_MINUTES: Final = 5
MIN_APPROACHING_LEAD_MINUTES: Final = 1
MAX_APPROACHING_LEAD_MINUTES: Final = 60
DEFAULT_RECENTLY_PASSED_MINUTES: Final = 3
MIN_RECENTLY_PASSED_MINUTES: Final = 0
MAX_RECENTLY_PASSED_MINUTES: Final = 10
DEFAULT_MAP_PASSED_MINUTES: Final = 10
MIN_MAP_PASSED_MINUTES: Final = 0
MAX_MAP_PASSED_MINUTES: Final = 30
DEFAULT_MAP_UPDATE_SECONDS: Final = 10
MIN_MAP_UPDATE_SECONDS: Final = 0
MAX_MAP_UPDATE_SECONDS: Final = 60
DEFAULT_UPDATE_INTERVAL_SECONDS: Final = 60
DEFAULT_STATIC_REFRESH_DAYS: Final = 7

MIN_HORIZON_MINUTES: Final = 10
MAX_HORIZON_MINUTES: Final = 360
MIN_LIST_SIZE: Final = 1
MAX_LIST_SIZE: Final = 20
MIN_RADIUS_M: Final = 20.0
MAX_RADIUS_M: Final = 2000.0
MIN_MAP_RADIUS_KM: Final = 0.0
MAX_MAP_RADIUS_KM: Final = 50.0
MIN_MAX_MAP_TRAINS: Final = 1
MAX_MAX_MAP_TRAINS: Final = 100
MIN_UPDATE_INTERVAL_SECONDS: Final = 30
MAX_UPDATE_INTERVAL_SECONDS: Final = 300
MIN_STATIC_REFRESH_DAYS: Final = 1
MAX_STATIC_REFRESH_DAYS: Final = 14

CATEGORY_LONG_DISTANCE: Final = "long_distance"
CATEGORY_REGIONAL: Final = "regional"
CATEGORY_SBAHN: Final = "sbahn"
CATEGORY_OTHER: Final = "other"
ALL_CATEGORY_GROUPS: Final = (
    CATEGORY_LONG_DISTANCE,
    CATEGORY_REGIONAL,
    CATEGORY_SBAHN,
    CATEGORY_OTHER,
)
DEFAULT_CATEGORIES: Final = [
    CATEGORY_LONG_DISTANCE,
    CATEGORY_REGIONAL,
    CATEGORY_SBAHN,
]

ATTR_TRAINS: Final = "trains"
ATTR_TOTAL_UPCOMING: Final = "total_upcoming"
ATTR_UPDATED_AT: Final = "updated_at"

DEFAULT_UPDATE_INTERVAL: Final = timedelta(seconds=DEFAULT_UPDATE_INTERVAL_SECONDS)
RT_MAX_AGE_SECONDS: Final = 180

SERVICE_NAME_GET_PASSAGES: Final = "get_passages"
SERVICE_NAME_REFRESH: Final = "refresh"

CACHE_DIRNAME: Final = "railradar"
INDEX_DB_NAME: Final = "index.sqlite"
STATIC_META_NAME: Final = "static_meta.json"

# Attribution required by the data licences.
DATA_ATTRIBUTION: Final = (
    "Fahrplandaten: DELFI e.V. / gtfs.de (CC BY 4.0). "
    "shapes.txt: OpenStreetMap-Mitwirkende (ODbL 1.0). "
    "Echtzeitdaten: gtfs.de / DELFI (CC BY-SA 4.0) oder DB OpenBoards "
    "(DB InfraGO, Free-Tarif). Bahnhofsverzeichnis: OpenStation / DB InfraGO (CC0)."
)
