"""Tests for the SQLite point index builder."""

from __future__ import annotations

import sqlite3
from datetime import date

from custom_components.railradar.gtfs_static import (
    clean_operator,
    infer_category,
    load_calendar,
    load_shape,
    load_trips_for_services,
    parse_time,
    read_meta,
)
from custom_components.railradar.models import CalendarRule


def test_parse_helpers() -> None:
    """GTFS parsing helpers handle edge cases."""
    assert parse_time("08:00:00") == 28800
    assert parse_time("25:30:15") == 91815
    assert parse_time("") is None
    assert parse_time("bad") is None
    assert clean_operator("800725 DB Regio AG Bayern") == "DB Regio AG Bayern"
    assert clean_operator("8007H2 DB Regio AG Bayern") == "DB Regio AG Bayern"
    assert clean_operator("ÖBB") == "ÖBB"


def test_category_inference() -> None:
    """Train categories are derived from line names and route types."""
    assert infer_category("ICE 25", "", 2) == ("ICE", "long_distance")
    assert infer_category("IC 2024", "", 2) == ("IC", "long_distance")
    assert infer_category("EC 62", "", 2) == ("EC", "long_distance")
    assert infer_category("NJ 40420", "", 2) == ("NJ", "long_distance")
    assert infer_category("RE2", "", 2) == ("RE", "regional")
    assert infer_category("RB 54", "", 2) == ("RB", "regional")
    assert infer_category("IRE 1", "", 2) == ("IRE", "regional")
    assert infer_category("S3", "", 2) == ("S", "sbahn")
    assert infer_category("", "S-Bahn", 109) == ("S", "sbahn")
    assert infer_category("R 12", "", 2) == ("R", "regional")
    assert infer_category("Bummelzug", "", 2) == ("Zug", "other")
    assert infer_category("TGV 123", "", 2, "SNCF") == ("TGV", "long_distance")


def test_index_built_with_expected_trips(index_path) -> None:
    """The builder keeps only trips within the radius."""
    conn = sqlite3.connect(index_path)
    try:
        meta = read_meta(conn)
        assert meta.trip_count == 5
        assert meta.shape_count == 2
        assert meta.radius == 150.0
        assert "test-rv" in meta.feed_version
        assert "test-fv" in meta.feed_version

        trips = load_trips_for_services(conn, {"rv:WEEK", "fv:WEEK"})
        assert set(trips) == {"rv:T_RE", "rv:T_S", "fv:T_ICE"}
        assert "rv:T_N" not in trips  # parallel route 167 m north

        re_trip = trips["rv:T_RE"]
        assert re_trip.line == "RE1"
        assert re_trip.category == "RE"
        assert re_trip.category_group == "regional"
        assert re_trip.operator == "DB Regio AG Test"
        assert re_trip.origin == "Alpha"
        assert re_trip.destination == "Delta"
        assert re_trip.pass_secs == 29670  # 08:14:30, halfway B->C
        assert re_trip.prev_seq == 1
        assert re_trip.next_seq == 2
        assert re_trip.crossing.lat == 48.0
        assert re_trip.crossing.lon == 11.02
        assert len(re_trip.stops) == 4
        assert trips["rv:T_S"].category_group == "sbahn"

        ice_trip = trips["fv:T_ICE"]
        assert ice_trip.category == "ICE"
        assert ice_trip.category_group == "long_distance"
        assert ice_trip.pass_secs == 36480  # 10:08:00, no stop at B/C
        assert ice_trip.prev_seq == 0
        assert ice_trip.next_seq == 1
    finally:
        conn.close()


def test_shape_is_stored(index_path) -> None:
    """Candidate shapes are stored with their full polyline."""
    conn = sqlite3.connect(index_path)
    try:
        shape = load_shape(conn, "S1")
        assert shape is not None
        points, crossing = shape
        assert len(points) == 6
        assert crossing.lon == 11.02
        assert load_shape(conn, "S3") is None
    finally:
        conn.close()


def test_calendar_and_exceptions(index_path) -> None:
    """Calendar rules and exception dates determine active services."""
    conn = sqlite3.connect(index_path)
    try:
        calendar = load_calendar(conn)
        assert calendar.is_active("rv:WEEK", date(2026, 12, 27))
        assert not calendar.is_active("rv:OFF", date(2026, 12, 27))
        assert calendar.is_active("rv:EXTRA", date(2026, 12, 27))
        assert "rv:EXTRA" in calendar.active_services(date(2026, 12, 27))
        assert not calendar.is_active("rv:EXTRA", date(2026, 12, 28))
        # Out-of-range date is inactive even for weekly service.
        assert not calendar.is_active("rv:WEEK", date(2027, 2, 1))
        # Exception removal overrides the regular rule.
        calendar.exceptions.setdefault("rv:WEEK", {})[date(2026, 12, 29)] = 2
        assert not calendar.is_active("rv:WEEK", date(2026, 12, 29))
        # Unknown service with no exception is inactive.
        assert not calendar.is_active("missing", date(2026, 12, 27))
    finally:
        conn.close()


def test_calendar_rule_dataclass() -> None:
    """The calendar model handles weekday masks."""
    calendar_rule = CalendarRule("x", 1, date(2026, 1, 1), date(2026, 12, 31))
    assert calendar_rule.weekdays & 1
    assert not calendar_rule.weekdays & (1 << 1)
