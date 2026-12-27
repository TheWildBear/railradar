"""Shared test fixtures for RailRadar."""

from __future__ import annotations

import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

pytest_plugins = ["pytest_homeassistant_custom_component"]

TARGET_LAT = 48.0
TARGET_LON = 11.02
RADIUS = 150.0


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable loading our custom integration in all tests."""
    yield


def _csv(rows: list[list[str]]) -> str:
    return "\n".join(",".join(str(cell) for cell in row) for row in rows) + "\n"


def _write_zip(path: Path, files: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)


def _base_files(*, feed: str) -> dict[str, str]:
    """Return a small but structurally valid GTFS feed."""
    # A route along lat 48.0 from lon 11.00 to 11.05, with a stop roughly every
    # 800 m. Distances are rough metres (equirectangular at this latitude).
    if feed == "rv":
        shapes = _csv(
            [
                ["shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence", "shape_dist_traveled"],
                ["S1", "48.0", "11.0", "0", "0"],
                ["S1", "48.0", "11.01", "1", "744"],
                ["S1", "48.0", "11.02", "2", "1488"],
                ["S1", "48.0", "11.03", "3", "2232"],
                ["S1", "48.0", "11.04", "4", "2976"],
                ["S1", "48.0", "11.05", "5", "3720"],
                # Parallel route 167 m north: outside a 150 m radius.
                ["S3", "48.0015", "11.0", "0", "0"],
                ["S3", "48.0015", "11.01", "1", "744"],
                ["S3", "48.0015", "11.02", "2", "1488"],
                ["S3", "48.0015", "11.03", "3", "2232"],
                ["S3", "48.0015", "11.04", "4", "2976"],
                ["S3", "48.0015", "11.05", "5", "3720"],
            ]
        )
        stops = _csv(
            [
                ["stop_name", "parent_station", "stop_id", "stop_lat", "stop_lon", "location_type"],
                ["Alpha", "", "A", "48.0", "11.0", ""],
                ["Beta", "", "B", "48.0", "11.01", ""],
                ["Gamma", "", "C", "48.0", "11.03", ""],
                ["Delta", "", "D", "48.0", "11.05", ""],
                ["North A", "", "NA", "48.0015", "11.0", ""],
                ["North D", "", "ND", "48.0015", "11.05", ""],
            ]
        )
        regular_times = (
            ["A", "08:00:00", "08:00:00", "0", "0"],
            ["B", "08:08:00", "08:09:00", "1", "744"],
            ["C", "08:20:00", "08:21:00", "2", "2232"],
            ["D", "08:29:00", "08:29:00", "3", "3720"],
        )
        sbahn_times = (
            ["A", "09:00:00", "09:00:00", "0", "0"],
            ["B", "09:08:00", "09:09:00", "1", "744"],
            ["C", "09:20:00", "09:21:00", "2", "2232"],
            ["D", "09:29:00", "09:29:00", "3", "3720"],
        )
        north_times = (
            ["NA", "08:05:00", "08:05:00", "0", "0"],
            ["ND", "08:25:00", "08:25:00", "1", "3720"],
        )
        stop_times_rows = [["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence", "pickup_type", "drop_off_type", "shape_dist_traveled"]]
        for trip, times in (
            ("T_RE", regular_times),
            ("T_S", sbahn_times),
            ("T_OFF", regular_times),
            ("T_EXTRA", regular_times),
            ("T_N", north_times),
        ):
            for stop_id, arr, dep, seq, dist in times:
                stop_times_rows.append([trip, arr, dep, stop_id, seq, "", "", dist])
        trips = _csv(
            [
                ["route_id", "service_id", "shape_id", "trip_id"],
                ["R_RE", "WEEK", "S1", "T_RE"],
                ["R_S", "WEEK", "S1", "T_S"],
                ["R_RE", "OFF", "S1", "T_OFF"],
                ["R_RE", "EXTRA", "S1", "T_EXTRA"],
                ["R_N", "WEEK", "S3", "T_N"],
            ]
        )
        routes = _csv(
            [
                ["route_long_name", "route_short_name", "agency_id", "route_type", "route_id"],
                ["", "RE1", "AG1", "2", "R_RE"],
                ["", "S1", "AG1", "2", "R_S"],
                ["", "RB9", "AG1", "2", "R_N"],
            ]
        )
        agency = _csv(
            [
                ["agency_id", "agency_name", "agency_url", "agency_timezone", "agency_lang"],
                ["AG1", "800725 DB Regio AG Test", "https://example.invalid", "Europe/Berlin", "de"],
            ]
        )
        calendar_rows = [
            ["service_id", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "start_date", "end_date"],
            ["WEEK", "1", "1", "1", "1", "1", "1", "1", "20261201", "20270131"],
            ["OFF", "0", "0", "0", "0", "0", "0", "0", "20261201", "20270131"],
        ]
        exception_rows = [
            ["service_id", "exception_type", "date"],
            ["EXTRA", "1", "20261227"],
        ]
    else:
        # Long-distance feed: direct A -> D, no stop at B/C, still crosses the point.
        shapes = _csv(
            [
                ["shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence", "shape_dist_traveled"],
                ["FS1", "48.0", "11.0", "0", "0"],
                ["FS1", "48.0", "11.01", "1", "744"],
                ["FS1", "48.0", "11.02", "2", "1488"],
                ["FS1", "48.0", "11.03", "3", "2232"],
                ["FS1", "48.0", "11.04", "4", "2976"],
                ["FS1", "48.0", "11.05", "5", "3720"],
            ]
        )
        stops = _csv(
            [
                ["stop_name", "parent_station", "stop_id", "stop_lat", "stop_lon", "location_type"],
                ["Alpha", "", "A", "48.0", "11.0", ""],
                ["Delta", "", "D", "48.0", "11.05", ""],
            ]
        )
        stop_times_rows = [
            ["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence", "pickup_type", "drop_off_type", "shape_dist_traveled"],
            ["T_ICE", "10:00:00", "10:00:00", "A", "0", "", "", "0"],
            ["T_ICE", "10:20:00", "10:20:00", "D", "1", "", "", "3720"],
        ]
        trips = _csv(
            [
                ["route_id", "service_id", "shape_id", "trip_id"],
                ["FR_ICE", "WEEK", "FS1", "T_ICE"],
            ]
        )
        routes = _csv(
            [
                ["route_long_name", "route_short_name", "agency_id", "route_type", "route_id"],
                ["", "ICE 99", "FAG", "2", "FR_ICE"],
            ]
        )
        agency = _csv(
            [
                ["agency_id", "agency_name", "agency_url", "agency_timezone", "agency_lang"],
                ["FAG", "DB Fernverkehr AG", "https://example.invalid", "Europe/Berlin", "de"],
            ]
        )
        calendar_rows = [
            ["service_id", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "start_date", "end_date"],
            ["WEEK", "1", "1", "1", "1", "1", "1", "1", "20261201", "20270131"],
        ]
        exception_rows = [["service_id", "exception_type", "date"]]

    return {
        "agency.txt": agency,
        "routes.txt": routes,
        "trips.txt": trips,
        "stops.txt": stops,
        "stop_times.txt": _csv(stop_times_rows),
        "shapes.txt": shapes,
        "calendar.txt": _csv(calendar_rows),
        "calendar_dates.txt": _csv(exception_rows),
        "feed_info.txt": _csv(
            [
                ["feed_publisher_name", "feed_publisher_url", "feed_lang", "feed_version"],
                ["test", "https://example.invalid", "de", f"test-{feed}"],
            ]
        ),
    }


@pytest.fixture(scope="session")
def gtfs_zips(tmp_path_factory) -> dict[str, Path]:
    """Write synthetic GTFS ZIP files for both feeds."""
    base = tmp_path_factory.mktemp("gtfs")
    paths: dict[str, Path] = {}
    for feed in ("fv", "rv"):
        path = base / f"{feed}.zip"
        _write_zip(path, _base_files(feed=feed))
        paths[feed] = path
    return paths


@pytest.fixture(scope="session")
def index_path(tmp_path_factory, gtfs_zips) -> Path:
    """Build one shared SQLite index for the synthetic feeds."""
    from custom_components.railradar.gtfs_static import build_point_index

    base = tmp_path_factory.mktemp("index")
    path = base / "index.sqlite"
    build_point_index(gtfs_zips, TARGET_LAT, TARGET_LON, RADIUS, path)
    return path


@pytest.fixture
def feed_dir(tmp_path) -> Path:
    """Return a writable cache directory for feed manager tests."""
    path = tmp_path / "railradar"
    path.mkdir()
    return path


@pytest.fixture(scope="session")
def rt_payload() -> bytes:
    """Build a GTFS-RT feed: +120 s on the RE1, cancelled S-Bahn, +60 s on ICE."""
    from google.transit import gtfs_realtime_pb2 as pb

    msg = pb.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    msg.header.timestamp = int(datetime(2026, 12, 27, 8, 10, tzinfo=UTC).timestamp())

    def add(trip_id: str, delays: dict[str, tuple[int, int]], *, cancel: bool = False) -> None:
        entity = msg.entity.add()
        entity.id = f"e-{trip_id}"
        tu = entity.trip_update
        tu.trip.trip_id = trip_id
        if cancel:
            tu.trip.schedule_relationship = 3
        for seq, (arr_delay, dep_delay) in delays.items():
            stu = tu.stop_time_update.add()
            stu.stop_sequence = seq
            stu.arrival.delay = arr_delay
            stu.departure.delay = dep_delay

    add("T_RE", {1: (60, 80), 2: (120, 140)})
    add("T_S", {}, cancel=True)
    add("T_ICE", {0: (60, 60), 1: (60, 60)})
    return msg.SerializeToString()


@pytest.fixture
def rt_feed(rt_payload):
    """Return the parsed realtime fixture."""
    from custom_components.railradar.gtfs_rt import parse_feed

    return parse_feed(rt_payload)


ENTRY_DATA = {
    "name": "Test Bridge",
    "location": {"latitude": 48.0, "longitude": 11.02, "radius": 150.0},
}
ENTRY_OPTIONS = {
    "horizon_minutes": 180,
    "list_size": 5,
    "approaching_lead_minutes": 5,
    "map_radius_km": 20.0,
    "max_map_trains": 10,
    "update_interval_seconds": 60,
    "static_refresh_days": 7,
    "categories": ["regional", "sbahn", "long_distance"],
}


@pytest.fixture
def entry(hass):
    """Add a configured point to Home Assistant."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    config_entry = MockConfigEntry(
        domain="railradar",
        title="Test Bridge",
        unique_id="48.0000,11.0200",
        data=ENTRY_DATA,
        options=ENTRY_OPTIONS,
        entry_id="test_entry",
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture
def index_mock(index_path, rt_feed):
    """Patch static index creation and realtime fetching."""
    from unittest.mock import patch

    from custom_components.railradar.coordinator import RailRadarCoordinator
    from custom_components.railradar.feed_manager import FeedManager

    async def _ensure_index(self, entry_id, latitude, longitude, radius, refresh_days, *, force=False):
        return index_path

    async def _fetch_rt(self):
        return rt_feed, None

    with (
        patch.object(FeedManager, "async_ensure_index", _ensure_index),
        patch.object(RailRadarCoordinator, "_async_fetch_rt", _fetch_rt),
    ):
        yield


@pytest.fixture
def frozen_time(freezer):
    """Freeze time at 08:10 local time (07:10 UTC) on the fixture date."""
    freezer.move_to("2026-12-27T07:10:00+00:00")
    yield freezer
