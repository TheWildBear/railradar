"""Config, options and reconfigure flows for RailRadar."""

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
    LocationSelector,
    LocationSelectorConfig,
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
    CONF_APPROACHING_LEAD_MINUTES,
    CONF_CATEGORIES,
    CONF_HORIZON_MINUTES,
    CONF_LIST_SIZE,
    CONF_LOCATION,
    CONF_MAP_RADIUS_KM,
    CONF_MAX_MAP_TRAINS,
    CONF_NAME,
    CONF_STATIC_REFRESH_DAYS,
    CONF_UPDATE_INTERVAL_SECONDS,
    DEFAULT_APPROACHING_LEAD_MINUTES,
    DEFAULT_CATEGORIES,
    DEFAULT_HORIZON_MINUTES,
    DEFAULT_LIST_SIZE,
    DEFAULT_MAP_RADIUS_KM,
    DEFAULT_MAX_MAP_TRAINS,
    DEFAULT_RADIUS_M,
    DEFAULT_STATIC_REFRESH_DAYS,
    DEFAULT_UPDATE_INTERVAL_SECONDS,
    DOMAIN,
    GTFS_FEEDS,
    GTFS_REALTIME_URL,
    MAX_APPROACHING_LEAD_MINUTES,
    MAX_HORIZON_MINUTES,
    MAX_LIST_SIZE,
    MAX_MAP_RADIUS_KM,
    MAX_MAX_MAP_TRAINS,
    MAX_RADIUS_M,
    MAX_STATIC_REFRESH_DAYS,
    MAX_UPDATE_INTERVAL_SECONDS,
    MIN_APPROACHING_LEAD_MINUTES,
    MIN_HORIZON_MINUTES,
    MIN_LIST_SIZE,
    MIN_MAP_RADIUS_KM,
    MIN_MAX_MAP_TRAINS,
    MIN_RADIUS_M,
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


def _point_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_NAME): TextSelector(
                TextSelectorConfig(type=TextSelectorType.TEXT)
            ),
            vol.Required(CONF_LOCATION): LocationSelector(
                LocationSelectorConfig(radius=True)
            ),
        }
    )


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
    ):
        result[key] = int(result[key])
    result[CONF_MAP_RADIUS_KM] = float(result[CONF_MAP_RADIUS_KM])
    result[CONF_CATEGORIES] = list(result.get(CONF_CATEGORIES, DEFAULT_CATEGORIES))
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

    def _validate_location(
        self, location: dict[str, Any]
    ) -> tuple[float, float, float] | None:
        try:
            lat = float(location["latitude"])
            lon = float(location["longitude"])
            radius = float(location.get("radius", DEFAULT_RADIUS_M))
        except (KeyError, TypeError, ValueError):
            return None
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return None
        if not (MIN_RADIUS_M <= radius <= MAX_RADIUS_M):
            return None
        return lat, lon, radius

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the point name and location."""
        errors: dict[str, str] = {}
        if user_input is not None:
            name = _make_title(user_input[CONF_NAME])
            location = self._validate_location(user_input[CONF_LOCATION])
            if not name or len(name) > 80:
                errors[CONF_NAME] = "invalid_name"
            elif location is None:
                errors[CONF_LOCATION] = "invalid_location"
            else:
                lat, lon, radius = location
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
                            CONF_MAP_RADIUS_KM: DEFAULT_MAP_RADIUS_KM,
                            CONF_MAX_MAP_TRAINS: DEFAULT_MAX_MAP_TRAINS,
                            CONF_UPDATE_INTERVAL_SECONDS: DEFAULT_UPDATE_INTERVAL_SECONDS,
                            CONF_STATIC_REFRESH_DAYS: DEFAULT_STATIC_REFRESH_DAYS,
                            CONF_CATEGORIES: list(DEFAULT_CATEGORIES),
                        },
                    )
        return self.async_show_form(
            step_id="user",
            data_schema=_point_schema(),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow changing name, point, radius and categories later."""
        entry = self._get_reconfigure_entry()
        current_lat, current_lon, current_radius = point_coordinates(dict(entry.data))
        errors: dict[str, str] = {}
        if user_input is not None:
            name = _make_title(user_input[CONF_NAME])
            location = self._validate_location(user_input[CONF_LOCATION])
            if not name or len(name) > 80:
                errors[CONF_NAME] = "invalid_name"
            elif location is None:
                errors[CONF_LOCATION] = "invalid_location"
            else:
                lat, lon, radius = location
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
        suggested = {
            CONF_NAME: entry.title or entry.data.get(CONF_NAME, ""),
            CONF_LOCATION: {
                "latitude": current_lat,
                "longitude": current_lon,
                "radius": current_radius,
            },
        }
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(_point_schema(), suggested),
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
            return self.async_create_entry(data=_normalize_options(user_input))
        return self.async_show_form(
            step_id="init",
            data_schema=_options_schema(current),
            description_placeholders={"version": VERSION},
        )
