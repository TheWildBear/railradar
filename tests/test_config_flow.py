"""Tests for the RailRadar config, options and reconfigure flows."""

from __future__ import annotations

from unittest.mock import patch

import aiohttp
import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.railradar.config_flow import RailRadarConfigFlow
from custom_components.railradar.const import (
    CONF_APPROACHING_LEAD_MINUTES,
    CONF_CATEGORIES,
    CONF_HORIZON_MINUTES,
    CONF_LIST_SIZE,
    CONF_LOCATION,
    CONF_MAP_RADIUS_KM,
    CONF_MAX_MAP_TRAINS,
    CONF_NAME,
    CONF_RADIUS,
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


async def test_user_flow_creates_entry(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """The UI flow creates an entry with defaults."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test Bridge"
    entry = result["result"]
    assert entry.data == {
        CONF_NAME: "Test Bridge",
        CONF_LOCATION: {"latitude": 48.0, "longitude": 11.02, "radius": 150.0},
    }
    assert entry.options[CONF_HORIZON_MINUTES] == DEFAULT_HORIZON_MINUTES
    assert entry.options[CONF_LIST_SIZE] == DEFAULT_LIST_SIZE
    assert entry.options[CONF_MAP_RADIUS_KM] == DEFAULT_MAP_RADIUS_KM
    assert entry.options[CONF_MAX_MAP_TRAINS] == DEFAULT_MAX_MAP_TRAINS
    assert entry.options[CONF_UPDATE_INTERVAL_SECONDS] == DEFAULT_UPDATE_INTERVAL_SECONDS
    assert entry.options[CONF_STATIC_REFRESH_DAYS] == DEFAULT_STATIC_REFRESH_DAYS
    assert entry.options[CONF_APPROACHING_LEAD_MINUTES] == DEFAULT_APPROACHING_LEAD_MINUTES
    assert entry.options[CONF_CATEGORIES] == DEFAULT_CATEGORIES
    assert entry.unique_id == "48.0000,11.0200"


async def test_user_flow_defaults_radius_when_missing(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """A location without radius falls back to 150 m."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Bridge",
            CONF_LOCATION: {"latitude": 48.0, "longitude": 11.02},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data[CONF_LOCATION][CONF_RADIUS] == 150.0


async def test_user_flow_rejects_invalid_input(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """Invalid name, coordinate/radius and connection errors are shown."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "   ",
            CONF_LOCATION: {"latitude": 48.0, "longitude": 11.02, "radius": 150.0},
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_NAME: "invalid_name"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Bridge",
            CONF_LOCATION: {"latitude": 48.0, "longitude": 11.02, "radius": 5.0},
        },
    )
    assert result["errors"] == {CONF_LOCATION: "invalid_location"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Bridge",
            CONF_LOCATION: {"latitude": 95.0, "longitude": 11.02, "radius": 150.0},
        },
    )
    assert result["errors"] == {CONF_LOCATION: "invalid_location"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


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
        data=USER_INPUT,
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
        data=USER_INPUT,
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
            CONF_MAP_RADIUS_KM: 12.0,
            CONF_MAX_MAP_TRAINS: 20.0,
            CONF_UPDATE_INTERVAL_SECONDS: 45.0,
            CONF_STATIC_REFRESH_DAYS: 3.0,
            CONF_CATEGORIES: ["regional", "sbahn"],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_HORIZON_MINUTES: 240,
        CONF_LIST_SIZE: 8,
        CONF_APPROACHING_LEAD_MINUTES: 10,
        CONF_MAP_RADIUS_KM: 12.0,
        CONF_MAX_MAP_TRAINS: 20,
        CONF_UPDATE_INTERVAL_SECONDS: 45,
        CONF_STATIC_REFRESH_DAYS: 3,
        CONF_CATEGORIES: ["regional", "sbahn"],
    }


async def test_reconfigure_flow(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """Reconfigure changes name, coordinate and radius."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Old",
        unique_id="48.0000,11.0200",
        data=USER_INPUT,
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
        {
            CONF_NAME: "New Bridge",
            CONF_LOCATION: {"latitude": 48.1, "longitude": 11.1, "radius": 200.0},
        },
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
        data=USER_INPUT,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Mine",
            CONF_LOCATION: {"latitude": 48.2, "longitude": 11.2, "radius": 150.0},
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.unique_id == "48.0000,11.0200"


def test_validate_location_edge_cases(hass: HomeAssistant) -> None:
    """Malformed location dictionaries are rejected instead of raising."""
    flow = RailRadarConfigFlow()
    flow.hass = hass
    assert flow._validate_location({}) is None
    assert flow._validate_location({"latitude": "abc", "longitude": 11.0}) is None
    assert flow._validate_location({"latitude": None, "longitude": 11.0}) is None
    assert flow._validate_location({"latitude": 48.0, "longitude": 11.0, "radius": 150.0}) == (
        48.0,
        11.02 - 0.02,
        150.0,
    )


async def test_reconfigure_invalid_input(hass: HomeAssistant, connection_ok, mock_setup_entry) -> None:
    """Reconfigure shows validation errors and keeps the entry unchanged."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Old",
        unique_id="48.0000,11.0200",
        data=USER_INPUT,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_NAME: " ",
            CONF_LOCATION: {"latitude": 48.0, "longitude": 11.02, "radius": 150.0},
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_NAME: "invalid_name"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Valid",
            CONF_LOCATION: {"latitude": 48.0, "longitude": 11.02, "radius": 5.0},
        },
    )
    assert result["errors"] == {CONF_LOCATION: "invalid_location"}
    assert entry.title == "Old"
