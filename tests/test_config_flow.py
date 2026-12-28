"""Tests for the RailRadar config, options and reconfigure flows."""

from __future__ import annotations

from unittest.mock import patch

import aiohttp
import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.railradar.config_flow import (
    RailRadarConfigFlow,
    _point_schema,
    validate_point,
)
from custom_components.railradar.const import (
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
    DEFAULT_HORIZON_MINUTES,
    DEFAULT_LIST_SIZE,
    DEFAULT_MAP_RADIUS_KM,
    DEFAULT_MAX_MAP_TRAINS,
    DEFAULT_STATIC_REFRESH_DAYS,
    DEFAULT_UPDATE_INTERVAL_SECONDS,
    DOMAIN,
)

USER_INPUT = {
    CONF_NAME: "Test Bridge",
    CONF_LATITUDE: 48.0,
    CONF_LONGITUDE: 11.02,
    CONF_RADIUS: 150.0,
}
ENTRY_DATA = {
    CONF_NAME: "Test Bridge",
    CONF_LOCATION: {"latitude": 48.0, "longitude": 11.02, "radius": 150.0},
}


@pytest.fixture
def mock_setup_entry():
    """Patch the setup entry point so config flows only create entries."""
    with patch(
        "custom_components.railradar.async_setup_entry", return_value=True
    ) as mock:
        yield mock


@pytest.fixture
def connection_ok():
    """Pretend the connection test succeeds."""
    with patch.object(
        RailRadarConfigFlow, "_async_test_connection", return_value=True
    ) as mock:
        yield mock


def test_validate_point() -> None:
    """Raw point values are validated with field-specific error keys."""
    assert validate_point(48.0, 11.02, 150.0) == {}
    assert validate_point("48.0", "11.02", "150") == {}
    assert validate_point("abc", 11.0, 150) == {CONF_LATITUDE: "invalid_latitude"}
    assert validate_point(None, 11.0, 150) == {CONF_LATITUDE: "invalid_latitude"}
    assert validate_point(95.0, 11.0, 150) == {CONF_LATITUDE: "invalid_latitude"}
    assert validate_point(48.0, "abc", 150) == {CONF_LONGITUDE: "invalid_longitude"}
    assert validate_point(48.0, 200.0, 150) == {CONF_LONGITUDE: "invalid_longitude"}
    assert validate_point(48.0, 11.0, "abc") == {CONF_RADIUS: "invalid_radius"}
    assert validate_point(48.0, 11.0, 5) == {CONF_RADIUS: "invalid_radius"}
    assert validate_point(48.0, 11.0, 5000) == {CONF_RADIUS: "invalid_radius"}
    assert set(validate_point(100.0, 200.0, 1)) == {
        CONF_LATITUDE,
        CONF_LONGITUDE,
        CONF_RADIUS,
    }


def test_point_schema_has_plain_fields() -> None:
    """The setup form uses plain number fields and no location picker."""
    schema = _point_schema(
        {CONF_NAME: "Bridge", CONF_LATITUDE: 48.0, CONF_LONGITUDE: 11.02, CONF_RADIUS: 150.0}
    )
    keys = {str(key) for key in schema.schema}
    assert keys == {CONF_NAME, CONF_LATITUDE, CONF_LONGITUDE, CONF_RADIUS}
    validated = schema({CONF_NAME: "Bridge", CONF_LATITUDE: 48.0, CONF_LONGITUDE: 11.02, CONF_RADIUS: 150.0})
    assert validated[CONF_RADIUS] == 150.0
    # Schema defaults fill missing fields.
    defaulted = _point_schema()({CONF_NAME: "Bridge"})
    assert defaulted[CONF_LATITUDE] == 0.0
    assert defaulted[CONF_LONGITUDE] == 0.0
    assert defaulted[CONF_RADIUS] == 150.0


async def test_user_flow_creates_entry(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """The UI flow creates an entry with defaults."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}
    field_names = {str(key) for key in result["data_schema"].schema}
    assert field_names == {CONF_NAME, CONF_LATITUDE, CONF_LONGITUDE, CONF_RADIUS}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test Bridge"
    entry = result["result"]
    assert entry.data == ENTRY_DATA
    assert entry.options[CONF_HORIZON_MINUTES] == DEFAULT_HORIZON_MINUTES
    assert entry.options[CONF_LIST_SIZE] == DEFAULT_LIST_SIZE
    assert entry.options[CONF_MAP_RADIUS_KM] == DEFAULT_MAP_RADIUS_KM
    assert entry.options[CONF_MAX_MAP_TRAINS] == DEFAULT_MAX_MAP_TRAINS
    assert entry.options[CONF_UPDATE_INTERVAL_SECONDS] == DEFAULT_UPDATE_INTERVAL_SECONDS
    assert entry.options[CONF_STATIC_REFRESH_DAYS] == DEFAULT_STATIC_REFRESH_DAYS
    assert entry.options[CONF_APPROACHING_LEAD_MINUTES] == DEFAULT_APPROACHING_LEAD_MINUTES
    assert entry.options[CONF_RECENTLY_PASSED_MINUTES] == 3
    assert entry.options[CONF_MAP_PASSED_MINUTES] == 10
    assert entry.options[CONF_MAP_UPDATE_SECONDS] == 10
    assert entry.options[CONF_CATEGORIES] == DEFAULT_CATEGORIES
    assert entry.unique_id == "48.0000,11.0200"


async def test_user_flow_defaults(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """Missing radius falls back to 150 m; form prefills home coordinates."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NAME: "Bridge", CONF_LATITUDE: 48.0, CONF_LONGITUDE: 11.02},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data[CONF_LOCATION][CONF_RADIUS] == 150.0


async def test_user_flow_invalid_name_and_handler_errors(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """Validation errors are returned as form errors."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NAME: "   ", CONF_LATITUDE: 48.0, CONF_LONGITUDE: 11.02, CONF_RADIUS: 150.0},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_NAME: "invalid_name"}

    # The selector rejects out-of-range values before the handler in real
    # forms. Calling the step directly still exercises the handler validation.
    flow = RailRadarConfigFlow()
    flow.hass = hass
    flow.context = {"source": config_entries.SOURCE_USER}
    direct = await flow.async_step_user(
        {CONF_NAME: "Bridge", CONF_LATITUDE: 95.0, CONF_LONGITUDE: 200.0, CONF_RADIUS: 5.0}
    )
    assert direct["type"] is FlowResultType.FORM
    assert direct["errors"] == {
        CONF_LATITUDE: "invalid_latitude",
        CONF_LONGITUDE: "invalid_longitude",
        CONF_RADIUS: "invalid_radius",
    }


async def test_user_flow_cannot_connect(hass: HomeAssistant, mock_setup_entry) -> None:
    """A failed connection test shows a form error and creates nothing."""
    with patch.object(
        RailRadarConfigFlow, "_async_test_connection", return_value=False
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_duplicate_point_aborts(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """The same coordinate cannot be configured twice."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Existing",
        unique_id="48.0000,11.0200",
        data=ENTRY_DATA,
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_connection_test_real_failure(hass: HomeAssistant) -> None:
    """The real connection test reports False on network errors."""
    flow = RailRadarConfigFlow()
    flow.hass = hass
    flow.context = {"source": config_entries.SOURCE_USER}

    class BrokenSession:
        def head(self, *args, **kwargs):
            raise aiohttp.ClientError("offline")

    with patch(
        "custom_components.railradar.config_flow.async_get_clientsession",
        return_value=BrokenSession(),
    ):
        assert await flow._async_test_connection() is False


async def test_connection_test_success(hass: HomeAssistant) -> None:
    """The real connection test returns True when both HEAD requests succeed."""
    flow = RailRadarConfigFlow()
    flow.hass = hass
    calls: list[str] = []

    class Response:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def raise_for_status(self):
            return None

    class WorkingSession:
        def head(self, url, **kwargs):
            calls.append(url)
            return Response()

    with patch(
        "custom_components.railradar.config_flow.async_get_clientsession",
        return_value=WorkingSession(),
    ):
        assert await flow._async_test_connection() is True
    assert len(calls) == 2


async def test_options_flow(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """The options flow validates and stores all tunables."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test Bridge",
        unique_id="48.0000,11.0200",
        data=ENTRY_DATA,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_HORIZON_MINUTES: 240.0,
            CONF_LIST_SIZE: 8.0,
            CONF_APPROACHING_LEAD_MINUTES: 10.0,
            CONF_RECENTLY_PASSED_MINUTES: 6.0,
            CONF_MAP_PASSED_MINUTES: 15.0,
            CONF_MAP_RADIUS_KM: 12.0,
            CONF_MAP_UPDATE_SECONDS: 5.0,
            CONF_MAX_MAP_TRAINS: 20.0,
            CONF_UPDATE_INTERVAL_SECONDS: 45.0,
            CONF_STATIC_REFRESH_DAYS: 3.0,
            CONF_CATEGORIES: ["regional", "sbahn"],
            CONF_LIVE_MODE: "hybrid",
            CONF_GTFS_FILL_INTERVAL_SECONDS: 120.0,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_HORIZON_MINUTES: 240,
        CONF_LIST_SIZE: 8,
        CONF_APPROACHING_LEAD_MINUTES: 10,
        CONF_RECENTLY_PASSED_MINUTES: 6,
        CONF_MAP_PASSED_MINUTES: 15,
        CONF_MAP_RADIUS_KM: 12.0,
        CONF_MAP_UPDATE_SECONDS: 5,
        CONF_MAX_MAP_TRAINS: 20,
        CONF_UPDATE_INTERVAL_SECONDS: 45,
        CONF_STATIC_REFRESH_DAYS: 3,
        CONF_CATEGORIES: ["regional", "sbahn"],
        CONF_LIVE_MODE: "hybrid",
        CONF_GTFS_FILL_INTERVAL_SECONDS: 120,
        CONF_OPENBOARDS_FALLBACK: True,
        CONF_OPENBOARDS_CLIENT_ID: "",
    }


async def test_options_openboards_credentials(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """Credentials can be saved, a blank key keeps the old one and clear removes both."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test Bridge",
        unique_id="48.0000,11.0200",
        data=ENTRY_DATA,
        options={
            CONF_OPENBOARDS_API_KEY: "old-secret",
            CONF_OPENBOARDS_CLIENT_ID: "old-client",
        },
    )
    entry.add_to_hass(hass)
    base = {
        CONF_HORIZON_MINUTES: 120.0,
        CONF_LIST_SIZE: 5.0,
        CONF_APPROACHING_LEAD_MINUTES: 5.0,
        CONF_MAP_RADIUS_KM: 20.0,
        CONF_MAX_MAP_TRAINS: 30.0,
        CONF_UPDATE_INTERVAL_SECONDS: 60.0,
        CONF_STATIC_REFRESH_DAYS: 7.0,
        CONF_CATEGORIES: ["regional", "sbahn", "long_distance"],
        CONF_LIVE_MODE: "openboards",
        CONF_OPENBOARDS_FALLBACK: False,
        CONF_GTFS_FILL_INTERVAL_SECONDS: 180.0,
    }
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**base, CONF_OPENBOARDS_CLIENT_ID: "new-client"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_OPENBOARDS_API_KEY] == "old-secret"
    assert entry.options[CONF_OPENBOARDS_CLIENT_ID] == "new-client"
    assert entry.options[CONF_LIVE_MODE] == "openboards"
    assert entry.options[CONF_OPENBOARDS_FALLBACK] is False

    # A new key replaces the old one.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**base, CONF_OPENBOARDS_CLIENT_ID: "new-client", CONF_OPENBOARDS_API_KEY: "new-secret"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_OPENBOARDS_API_KEY] == "new-secret"

    # Clearing removes both credentials.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            **base,
            CONF_OPENBOARDS_CLIENT_ID: "new-client",
            CONF_OPENBOARDS_API_KEY: "new-secret",
            CONF_CLEAR_OPENBOARDS: True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_OPENBOARDS_API_KEY not in entry.options
    assert CONF_OPENBOARDS_CLIENT_ID not in entry.options


async def test_reconfigure_flow(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """Reconfigure changes name, coordinate and radius."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Old",
        unique_id="48.0000,11.0200",
        data=ENTRY_DATA,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NAME: "New Bridge", CONF_LATITUDE: 48.1, CONF_LONGITUDE: 11.1, CONF_RADIUS: 200.0},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.title == "New Bridge"
    assert entry.unique_id == "48.1000,11.1000"
    assert entry.data[CONF_LOCATION] == {
        "latitude": 48.1,
        "longitude": 11.1,
        "radius": 200.0,
    }


async def test_reconfigure_invalid_input(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """Reconfigure shows validation errors and keeps the entry unchanged."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Old",
        unique_id="48.0000,11.0200",
        data=ENTRY_DATA,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NAME: " ", CONF_LATITUDE: 48.0, CONF_LONGITUDE: 11.02, CONF_RADIUS: 150.0},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_NAME: "invalid_name"}
    assert entry.title == "Old"

    flow = RailRadarConfigFlow()
    flow.hass = hass
    flow.context = {"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    direct = await flow.async_step_reconfigure(
        {CONF_NAME: "Valid", CONF_LATITUDE: 95.0, CONF_LONGITUDE: 11.02, CONF_RADIUS: 150.0}
    )
    assert direct["type"] is FlowResultType.FORM
    assert direct["errors"] == {CONF_LATITUDE: "invalid_latitude"}
    assert entry.title == "Old"


async def test_reconfigure_rejects_duplicate(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """Reconfiguring onto another entry's coordinate is rejected."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        unique_id="48.2000,11.2000",
        data={
            CONF_NAME: "Other",
            CONF_LOCATION: {"latitude": 48.2, "longitude": 11.2, "radius": 150.0},
        },
    ).add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Mine",
        unique_id="48.0000,11.0200",
        data=ENTRY_DATA,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NAME: "Mine", CONF_LATITUDE: 48.2, CONF_LONGITUDE: 11.2, CONF_RADIUS: 150.0},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.unique_id == "48.0000,11.0200"
