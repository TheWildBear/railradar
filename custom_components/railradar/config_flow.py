"""Config, options and reconfigure flows for RailRadar.

Design notes
------------
* The point is entered with plain text/number fields (name, latitude,
  longitude, radius). The HA *location selector* was deliberately avoided:
  it can render as an empty form in the mobile app. Defaults are Home
  Assistant's home coordinates, so only the bridge values need typing.
* Latitude/longitude use ``step="any"`` because colourless number boxes with a
  fixed 0.001 step would quantise coordinates to ~110 m.
* The options flow keeps an existing OpenBoards API key when the password
  field is left blank; a separate boolean removes both credentials.
* Validation is duplicated in :func:`validate_point` so it can be unit-tested
  without the Home Assistant form machinery.
"""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    ALL_CATEGORY_GROUPS,
    ALL_LIVE_MODES,
    CONF_APPROACHING_LEAD_MINUTES,
    CONF_CATEGORIES,
    CONF_CLEAR_OPENBOARDS,
    CONF_GTFS_FILL_INTERVAL_SECONDS,
    CONF_HORIZON_MINUTES,
    CONF_LATITUDE,
    CONF_LIST_SIZE,
    CONF_LIVE_MODE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_MAP_PASSED_MINUTES,
    CONF_MAP_RADIUS_KM,
    CONF_MAP_UPDATE_SECONDS,
    CONF_MAX_MAP_TRAINS,
    CONF_NAME,
    CONF_OPENBOARDS_API_KEY,
    CONF_OPENBOARDS_CLIENT_ID,
    CONF_OPENBOARDS_FALLBACK,
    CONF_RADIUS,
    CONF_RECENTLY_PASSED_MINUTES,
    CONF_STATIC_REFRESH_DAYS,
    CONF_UPDATE_INTERVAL_SECONDS,
    DEFAULT_APPROACHING_LEAD_MINUTES,
    DEFAULT_CATEGORIES,
    DEFAULT_GTFS_FILL_INTERVAL_SECONDS,
    DEFAULT_HORIZON_MINUTES,
    DEFAULT_LIST_SIZE,
    DEFAULT_LIVE_MODE,
    DEFAULT_MAP_PASSED_MINUTES,
    DEFAULT_MAP_RADIUS_KM,
    DEFAULT_MAP_UPDATE_SECONDS,
    DEFAULT_MAX_MAP_TRAINS,
    DEFAULT_OPENBOARDS_FALLBACK,
    DEFAULT_RADIUS_M,
    DEFAULT_RECENTLY_PASSED_MINUTES,
    DEFAULT_STATIC_REFRESH_DAYS,
    DEFAULT_UPDATE_INTERVAL_SECONDS,
    DOMAIN,
    GTFS_FEEDS,
    GTFS_REALTIME_URL,
    MAX_APPROACHING_LEAD_MINUTES,
    MAX_GTFS_FILL_INTERVAL_SECONDS,
    MAX_HORIZON_MINUTES,
    MAX_LIST_SIZE,
    MAX_MAP_PASSED_MINUTES,
    MAX_MAP_RADIUS_KM,
    MAX_MAP_UPDATE_SECONDS,
    MAX_MAX_MAP_TRAINS,
    MAX_RADIUS_M,
    MAX_RECENTLY_PASSED_MINUTES,
    MAX_STATIC_REFRESH_DAYS,
    MAX_UPDATE_INTERVAL_SECONDS,
    MIN_APPROACHING_LEAD_MINUTES,
    MIN_GTFS_FILL_INTERVAL_SECONDS,
    MIN_HORIZON_MINUTES,
    MIN_LIST_SIZE,
    MIN_MAP_PASSED_MINUTES,
    MIN_MAP_RADIUS_KM,
    MIN_MAP_UPDATE_SECONDS,
    MIN_MAX_MAP_TRAINS,
    MIN_RADIUS_M,
    MIN_RECENTLY_PASSED_MINUTES,
    MIN_STATIC_REFRESH_DAYS,
    MIN_UPDATE_INTERVAL_SECONDS,
    VERSION,
)
from .coordinator import point_coordinates

_LOGGER = logging.getLogger(__name__)

CONNECT_TIMEOUT = aiohttp.ClientTimeout(total=20)


def _number_selector(
    minimum: float,
    maximum: float,
    step: float,
    unit: str | None = None,
) -> NumberSelector:
    """Build a boxed number selector, optionally with a unit."""
    if unit is None:
        return NumberSelector(
            NumberSelectorConfig(
                min=minimum, max=maximum, step=step, mode=NumberSelectorMode.BOX
            )
        )
    return NumberSelector(
        NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=step,
            mode=NumberSelectorMode.BOX,
            unit_of_measurement=unit,
        )
    )


def _categories_selector() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=list(ALL_CATEGORY_GROUPS),
            multiple=True,
            mode=SelectSelectorMode.LIST,
            translation_key="category",
        )
    )


def _point_schema(current: dict[str, Any] | None = None) -> vol.Schema:
    """Schema for the point.

    Deliberately uses plain number fields instead of the location picker: the
    location selector requires a non-empty map value and makes the HA mobile
    form render empty in some frontend versions.
    """
    current = current or {}
    lat_default = round(float(current.get(CONF_LATITUDE, 0.0)), 6)
    lon_default = round(float(current.get(CONF_LONGITUDE, 0.0)), 6)
    radius_default = float(current.get(CONF_RADIUS, DEFAULT_RADIUS_M))
    return vol.Schema(
        {
            vol.Required(CONF_NAME, default=str(current.get(CONF_NAME, ""))): TextSelector(
                TextSelectorConfig(type=TextSelectorType.TEXT)
            ),
            vol.Required(CONF_LATITUDE, default=lat_default): NumberSelector(
                NumberSelectorConfig(
                    min=-90.0,
                    max=90.0,
                    step="any",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Required(CONF_LONGITUDE, default=lon_default): NumberSelector(
                NumberSelectorConfig(
                    min=-180.0,
                    max=180.0,
                    step="any",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Required(CONF_RADIUS, default=radius_default): _number_selector(
                MIN_RADIUS_M, MAX_RADIUS_M, 10, "m"
            ),
        }
    )


def validate_point(latitude: Any, longitude: Any, radius: Any) -> dict[str, str]:
    """Validate raw point values and return field-specific error keys."""
    errors: dict[str, str] = {}
    try:
        lat = float(latitude)
    except (TypeError, ValueError):
        errors[CONF_LATITUDE] = "invalid_latitude"
    else:
        if not -90.0 <= lat <= 90.0:
            errors[CONF_LATITUDE] = "invalid_latitude"
    try:
        lon = float(longitude)
    except (TypeError, ValueError):
        errors[CONF_LONGITUDE] = "invalid_longitude"
    else:
        if not -180.0 <= lon <= 180.0:
            errors[CONF_LONGITUDE] = "invalid_longitude"
    try:
        rad = float(radius)
    except (TypeError, ValueError):
        errors[CONF_RADIUS] = "invalid_radius"
    else:
        if not MIN_RADIUS_M <= rad <= MAX_RADIUS_M:
            errors[CONF_RADIUS] = "invalid_radius"
    return errors


def _options_schema(current: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_HORIZON_MINUTES,
                default=int(current.get(CONF_HORIZON_MINUTES, DEFAULT_HORIZON_MINUTES)),
            ): _number_selector(
                MIN_HORIZON_MINUTES, MAX_HORIZON_MINUTES, 1, "min"
            ),
            vol.Required(
                CONF_LIST_SIZE,
                default=int(current.get(CONF_LIST_SIZE, DEFAULT_LIST_SIZE)),
            ): _number_selector(MIN_LIST_SIZE, MAX_LIST_SIZE, 1),
            vol.Required(
                CONF_APPROACHING_LEAD_MINUTES,
                default=int(
                    current.get(
                        CONF_APPROACHING_LEAD_MINUTES,
                        DEFAULT_APPROACHING_LEAD_MINUTES,
                    )
                ),
            ): _number_selector(
                MIN_APPROACHING_LEAD_MINUTES, MAX_APPROACHING_LEAD_MINUTES, 1, "min"
            ),
            vol.Required(
                CONF_RECENTLY_PASSED_MINUTES,
                default=int(
                    current.get(
                        CONF_RECENTLY_PASSED_MINUTES,
                        DEFAULT_RECENTLY_PASSED_MINUTES,
                    )
                ),
            ): _number_selector(
                MIN_RECENTLY_PASSED_MINUTES,
                MAX_RECENTLY_PASSED_MINUTES,
                1,
                "min",
            ),
            vol.Required(
                CONF_MAP_PASSED_MINUTES,
                default=int(
                    current.get(
                        CONF_MAP_PASSED_MINUTES, DEFAULT_MAP_PASSED_MINUTES
                    )
                ),
            ): _number_selector(
                MIN_MAP_PASSED_MINUTES,
                MAX_MAP_PASSED_MINUTES,
                1,
                "min",
            ),
            vol.Required(
                CONF_MAP_RADIUS_KM,
                default=float(current.get(CONF_MAP_RADIUS_KM, DEFAULT_MAP_RADIUS_KM)),
            ): _number_selector(
                MIN_MAP_RADIUS_KM, MAX_MAP_RADIUS_KM, 1, "km"
            ),
            vol.Required(
                CONF_MAX_MAP_TRAINS,
                default=int(current.get(CONF_MAX_MAP_TRAINS, DEFAULT_MAX_MAP_TRAINS)),
            ): _number_selector(MIN_MAX_MAP_TRAINS, MAX_MAX_MAP_TRAINS, 1),
            vol.Required(
                CONF_MAP_UPDATE_SECONDS,
                default=int(
                    current.get(CONF_MAP_UPDATE_SECONDS, DEFAULT_MAP_UPDATE_SECONDS)
                ),
            ): _number_selector(
                MIN_MAP_UPDATE_SECONDS, MAX_MAP_UPDATE_SECONDS, 1, "s"
            ),
            vol.Required(
                CONF_UPDATE_INTERVAL_SECONDS,
                default=int(
                    current.get(
                        CONF_UPDATE_INTERVAL_SECONDS, DEFAULT_UPDATE_INTERVAL_SECONDS
                    )
                ),
            ): _number_selector(
                MIN_UPDATE_INTERVAL_SECONDS, MAX_UPDATE_INTERVAL_SECONDS, 10, "s"
            ),
            vol.Required(
                CONF_STATIC_REFRESH_DAYS,
                default=int(
                    current.get(CONF_STATIC_REFRESH_DAYS, DEFAULT_STATIC_REFRESH_DAYS)
                ),
            ): _number_selector(
                MIN_STATIC_REFRESH_DAYS, MAX_STATIC_REFRESH_DAYS, 1, "d"
            ),
            vol.Required(
                CONF_CATEGORIES,
                default=list(
                    current.get(CONF_CATEGORIES, DEFAULT_CATEGORIES)
                ),
            ): _categories_selector(),
            vol.Required(
                CONF_LIVE_MODE,
                default=str(current.get(CONF_LIVE_MODE, DEFAULT_LIVE_MODE)),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=list(ALL_LIVE_MODES),
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="live_mode",
                )
            ),
            vol.Required(
                CONF_GTFS_FILL_INTERVAL_SECONDS,
                default=int(
                    current.get(
                        CONF_GTFS_FILL_INTERVAL_SECONDS,
                        DEFAULT_GTFS_FILL_INTERVAL_SECONDS,
                    )
                ),
            ): _number_selector(
                MIN_GTFS_FILL_INTERVAL_SECONDS,
                MAX_GTFS_FILL_INTERVAL_SECONDS,
                30,
                "s",
            ),
            vol.Required(
                CONF_OPENBOARDS_FALLBACK,
                default=bool(
                    current.get(
                        CONF_OPENBOARDS_FALLBACK, DEFAULT_OPENBOARDS_FALLBACK
                    )
                ),
            ): BooleanSelector(),
            vol.Optional(
                CONF_OPENBOARDS_CLIENT_ID,
                default=str(current.get(CONF_OPENBOARDS_CLIENT_ID) or ""),
            ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
            vol.Optional(CONF_OPENBOARDS_API_KEY): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
            vol.Optional(CONF_CLEAR_OPENBOARDS, default=False): BooleanSelector(),
        }
    )


def _normalize_options(user_input: dict[str, Any]) -> dict[str, Any]:
    """Coerce selector floats to ints where appropriate."""
    result = dict(user_input)
    for key in (
        CONF_HORIZON_MINUTES,
        CONF_LIST_SIZE,
        CONF_APPROACHING_LEAD_MINUTES,
        CONF_MAX_MAP_TRAINS,
        CONF_UPDATE_INTERVAL_SECONDS,
        CONF_STATIC_REFRESH_DAYS,
        CONF_GTFS_FILL_INTERVAL_SECONDS,
        CONF_RECENTLY_PASSED_MINUTES,
        CONF_MAP_PASSED_MINUTES,
        CONF_MAP_UPDATE_SECONDS,
    ):
        result[key] = int(result[key])
    result[CONF_MAP_RADIUS_KM] = float(result[CONF_MAP_RADIUS_KM])
    result[CONF_CATEGORIES] = list(result.get(CONF_CATEGORIES, DEFAULT_CATEGORIES))
    live_mode = str(result.get(CONF_LIVE_MODE, DEFAULT_LIVE_MODE))
    if live_mode not in ALL_LIVE_MODES:
        live_mode = DEFAULT_LIVE_MODE
    result[CONF_LIVE_MODE] = live_mode
    result[CONF_OPENBOARDS_FALLBACK] = bool(
        result.get(CONF_OPENBOARDS_FALLBACK, DEFAULT_OPENBOARDS_FALLBACK)
    )
    return result


def _make_title(name: str) -> str:
    return name.strip()


class RailRadarConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the UI setup of a RailRadar point."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> RailRadarOptionsFlow:
        """Return the options flow handler."""
        return RailRadarOptionsFlow()

    async def _async_test_connection(self) -> bool:
        """Check that the public timetable and realtime endpoints are reachable."""
        session = async_get_clientsession(self.hass)
        try:
            async with session.head(
                GTFS_FEEDS["rv"]["url"], timeout=CONNECT_TIMEOUT
            ) as resp:
                resp.raise_for_status()
            async with session.head(
                GTFS_REALTIME_URL, timeout=CONNECT_TIMEOUT
            ) as resp:
                resp.raise_for_status()
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            _LOGGER.debug("RailRadar connection test failed: %s", err)
            return False
        return True

    def _point_defaults(self) -> dict[str, Any]:
        """Default point values: Home Assistant's home coordinates."""
        return {
            CONF_NAME: "",
            CONF_LATITUDE: round(float(self.hass.config.latitude), 6),
            CONF_LONGITUDE: round(float(self.hass.config.longitude), 6),
            CONF_RADIUS: DEFAULT_RADIUS_M,
        }

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the point name, coordinates and radius."""
        errors: dict[str, str] = {}
        defaults = self._point_defaults()
        if user_input is not None:
            name = _make_title(str(user_input.get(CONF_NAME, "")))
            defaults = {
                CONF_NAME: user_input.get(CONF_NAME, ""),
                CONF_LATITUDE: user_input.get(CONF_LATITUDE, defaults[CONF_LATITUDE]),
                CONF_LONGITUDE: user_input.get(CONF_LONGITUDE, defaults[CONF_LONGITUDE]),
                CONF_RADIUS: user_input.get(CONF_RADIUS, defaults[CONF_RADIUS]),
            }
            if not name or len(name) > 80:
                errors[CONF_NAME] = "invalid_name"
            errors.update(
                validate_point(
                    user_input.get(CONF_LATITUDE),
                    user_input.get(CONF_LONGITUDE),
                    user_input.get(CONF_RADIUS, DEFAULT_RADIUS_M),
                )
            )
            if not errors:
                lat = round(float(user_input[CONF_LATITUDE]), 6)
                lon = round(float(user_input[CONF_LONGITUDE]), 6)
                radius = float(user_input.get(CONF_RADIUS, DEFAULT_RADIUS_M))
                unique_id = f"{lat:.4f},{lon:.4f}"
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                if not await self._async_test_connection():
                    errors["base"] = "cannot_connect"
                else:
                    return self.async_create_entry(
                        title=name,
                        data={
                            CONF_NAME: name,
                            CONF_LOCATION: {
                                "latitude": lat,
                                "longitude": lon,
                                "radius": radius,
                            },
                        },
                        options={
                            CONF_HORIZON_MINUTES: DEFAULT_HORIZON_MINUTES,
                            CONF_LIST_SIZE: DEFAULT_LIST_SIZE,
                            CONF_APPROACHING_LEAD_MINUTES: DEFAULT_APPROACHING_LEAD_MINUTES,
                            CONF_RECENTLY_PASSED_MINUTES: DEFAULT_RECENTLY_PASSED_MINUTES,
                            CONF_MAP_PASSED_MINUTES: DEFAULT_MAP_PASSED_MINUTES,
                            CONF_MAP_UPDATE_SECONDS: DEFAULT_MAP_UPDATE_SECONDS,
                            CONF_MAP_RADIUS_KM: DEFAULT_MAP_RADIUS_KM,
                            CONF_MAX_MAP_TRAINS: DEFAULT_MAX_MAP_TRAINS,
                            CONF_UPDATE_INTERVAL_SECONDS: DEFAULT_UPDATE_INTERVAL_SECONDS,
                            CONF_STATIC_REFRESH_DAYS: DEFAULT_STATIC_REFRESH_DAYS,
                            CONF_CATEGORIES: list(DEFAULT_CATEGORIES),
                        },
                    )
        return self.async_show_form(
            step_id="user",
            data_schema=_point_schema(defaults),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow changing name, point and radius later."""
        entry = self._get_reconfigure_entry()
        current_lat, current_lon, current_radius = point_coordinates(dict(entry.data))
        errors: dict[str, str] = {}
        defaults: dict[str, Any] = {
            CONF_NAME: entry.title or entry.data.get(CONF_NAME, ""),
            CONF_LATITUDE: current_lat,
            CONF_LONGITUDE: current_lon,
            CONF_RADIUS: current_radius,
        }
        if user_input is not None:
            name = _make_title(str(user_input.get(CONF_NAME, "")))
            defaults = {
                CONF_NAME: user_input.get(CONF_NAME, ""),
                CONF_LATITUDE: user_input.get(CONF_LATITUDE, current_lat),
                CONF_LONGITUDE: user_input.get(CONF_LONGITUDE, current_lon),
                CONF_RADIUS: user_input.get(CONF_RADIUS, current_radius),
            }
            if not name or len(name) > 80:
                errors[CONF_NAME] = "invalid_name"
            errors.update(
                validate_point(
                    user_input.get(CONF_LATITUDE),
                    user_input.get(CONF_LONGITUDE),
                    user_input.get(CONF_RADIUS, current_radius),
                )
            )
            if not errors:
                lat = round(float(user_input[CONF_LATITUDE]), 6)
                lon = round(float(user_input[CONF_LONGITUDE]), 6)
                radius = float(user_input.get(CONF_RADIUS, current_radius))
                unique_id = f"{lat:.4f},{lon:.4f}"
                for other in self.hass.config_entries.async_entries(DOMAIN):
                    if other.entry_id != entry.entry_id and other.unique_id == unique_id:
                        return self.async_abort(reason="already_configured")
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=unique_id,
                    title=name,
                    data={
                        **entry.data,
                        CONF_NAME: name,
                        CONF_LOCATION: {
                            "latitude": lat,
                            "longitude": lon,
                            "radius": radius,
                        },
                    },
                    reason="reconfigure_successful",
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_point_schema(defaults),
            errors=errors,
        )


class RailRadarOptionsFlow(OptionsFlow):
    """Handle options for an existing point."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and save the options."""
        entry = self.config_entry
        current = {
            CONF_HORIZON_MINUTES: DEFAULT_HORIZON_MINUTES,
            CONF_LIST_SIZE: DEFAULT_LIST_SIZE,
            CONF_APPROACHING_LEAD_MINUTES: DEFAULT_APPROACHING_LEAD_MINUTES,
            CONF_MAP_RADIUS_KM: DEFAULT_MAP_RADIUS_KM,
            CONF_MAX_MAP_TRAINS: DEFAULT_MAX_MAP_TRAINS,
            CONF_UPDATE_INTERVAL_SECONDS: DEFAULT_UPDATE_INTERVAL_SECONDS,
            CONF_STATIC_REFRESH_DAYS: DEFAULT_STATIC_REFRESH_DAYS,
            CONF_CATEGORIES: list(DEFAULT_CATEGORIES),
            **entry.options,
        }
        if user_input is not None:
            data = _normalize_options(user_input)
            clear = bool(data.pop(CONF_CLEAR_OPENBOARDS, False))
            new_api_key = str(data.pop(CONF_OPENBOARDS_API_KEY, "") or "").strip()
            old_api_key = str(entry.options.get(CONF_OPENBOARDS_API_KEY) or "")
            if clear:
                data.pop(CONF_OPENBOARDS_CLIENT_ID, None)
                data.pop(CONF_OPENBOARDS_API_KEY, None)
            else:
                data[CONF_OPENBOARDS_CLIENT_ID] = str(
                    data.get(CONF_OPENBOARDS_CLIENT_ID, "") or ""
                ).strip()
                if new_api_key:
                    data[CONF_OPENBOARDS_API_KEY] = new_api_key
                elif old_api_key:
                    # A blank password field keeps the stored key.
                    data[CONF_OPENBOARDS_API_KEY] = old_api_key
                else:
                    data.pop(CONF_OPENBOARDS_API_KEY, None)
            return self.async_create_entry(data=data)
        return self.async_show_form(
            step_id="init",
            data_schema=_options_schema(current),
            description_placeholders={"version": VERSION},
        )
