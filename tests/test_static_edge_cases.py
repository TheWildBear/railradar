"""Edge-case tests for the static GTFS index builder."""

from __future__ import annotations

import sqlite3
from datetime import date
from zipfile import BadZipFile, ZipFile

import pytest

from custom_components.railradar.gtfs_static import (
    _chunks,
    build_point_index,
    load_calendar,
    load_trips_for_services,
    read_feed_version,
    read_meta,
    remove_index,
    utc_now_iso,
)


def _csv(rows: list[list[str]]) -> str:
    return "\n".join(",".join(cell for cell in row) for row in rows) + "\n"


def _write_weird_feed(path) -> None:
    shapes = [
        ["shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence", "shape_dist_traveled"],
        # No shape_dist_traveled at all: fallback haversine distance.
        ["S_NODIST", "48.0", "11.0", "0", ""],
        ["S_NODIST", "48.0", "11.02", "1", ""],
        ["S_NODIST", "48.0", "11.04", "2", ""],
        # Zero-length segment plus a crossing on a later segment.
        ["S_ZERO", "48.0", "11.0", "0", "0"],
        ["S_ZERO", "48.0", "11.0", "1", "0"],
        ["S_ZERO", "48.0", "11.02", "2", "1488"],
        # Starts exactly on the target: vertex branch on the first point.
        ["S_ONE", "48.0", "11.02", "0", "0"],
        ["S_ONE", "48.0", "11.03", "1", "744"],
        # Invalid rows are ignored; the valid part is far away.
        ["S_INVALID", "", "11.0", "0", "0"],
        ["S_INVALID", "48.0", "", "1", "0"],
        ["S_INVALID", "49.0", "11.0", "2", "0"],
        # Exactly one valid point on the target.
        ["S_SINGLE", "48.0", "11.02", "0", "0"],
    ]
    # More than 50 candidate shapes force a batch flush in the shape store.
    for idx in range(55):
        shapes.extend(
            [
                [f"S_BATCH_{idx:02d}", "48.0", "11.0", "0", "0"],
                [f"S_BATCH_{idx:02d}", "48.0", "11.02", "1", "1488"],
                [f"S_BATCH_{idx:02d}", "48.0", "11.04", "2", "2976"],
            ]
        )
    stops = [
        ["stop_name", "parent_station", "stop_id", "stop_lat", "stop_lon", "location_type"],
        ["Alpha", "", "A", "48.0", "11.0", ""],
        ["Beta", "", "B", "48.0", "11.01", ""],
        ["Gamma", "", "C", "48.0", "11.03", ""],
        ["Delta", "", "D", "48.0", "11.05", ""],
        ["OnTarget", "", "X", "48.0", "11.02", ""],
        ["", "", "NONAME", "48.0", "11.06", ""],
        ["Broken", "", "BROKEN", "", "11.0", ""],
    ]
    stop_times = [
        ["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence", "pickup_type", "drop_off_type", "shape_dist_traveled"],
        # T_ODD: first departure missing (falls back to arrival), B arrival missing.
        ["T_ODD", "08:00:00", "", "A", "0", "", "", "0"],
        ["T_ODD", "", "08:05:00", "B", "1", "", "", "744"],
        ["T_ODD", "08:10:00", "", "C", "2", "", "", "2232"],
        ["T_ODD", "08:15:00", "08:15:00", "D", "3", "", "", "3720"],
        # T_VERTEX uses S_ONE and the fallback line name.
        ["T_VERTEX", "09:00:00", "09:00:00", "X", "0", "", "", "0"],
        ["T_VERTEX", "09:10:00", "09:10:00", "D", "1", "", "", "1488"],
        # T_TOOFEW has only one valid stop and is skipped.
        ["T_TOOFEW", "10:00:00", "10:00:00", "A", "0", "", "", "0"],
        # Rows that must be ignored.
        ["UNKNOWN", "10:00:00", "10:00:00", "A", "0", "", "", "0"],
        ["T_ODD", "10:00:00", "10:00:00", "A", "bad", "", "", "0"],
        ["T_ODD", "10:00:00", "10:00:00", "MISSING_STOP", "9", "", "", "0"],
        ["T_ODD", "10:00:00", "10:00:00", "D", "10", "", "", ""],
        ["T_ODD", "", "", "D", "11", "", "", "3720"],
    ]
    files = {
        "shapes.txt": _csv(shapes),
        "stops.txt": _csv(stops),
        "routes.txt": _csv(
            [
                ["route_long_name", "route_short_name", "agency_id", "route_type", "route_id"],
                ["", "RE1", "AG", "2", "R_RE"],
                ["", "", "UNKNOWN_AGENCY", "2", "R_EMPTY"],
            ]
        ),
        "agency.txt": _csv(
            [
                ["agency_id", "agency_name", "agency_url", "agency_timezone", "agency_lang"],
                ["AG", "800725 DB Regio AG Test", "https://example.invalid", "Europe/Berlin", "de"],
            ]
        ),
        "trips.txt": _csv(
            [
                ["route_id", "service_id", "shape_id", "trip_id"],
                ["R_RE", "WEEK", "S_NODIST", "T_ODD"],
                ["R_EMPTY", "WEEK", "S_ONE", "T_VERTEX"],
                ["R_RE", "WEEK", "S_ZERO", "T_TOOFEW"],
                ["", "WEEK", "S_ZERO", "T_BAD"],
            ]
        ),
        "stop_times.txt": _csv(stop_times),
        "calendar.txt": _csv(
            [
                ["service_id", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "start_date", "end_date"],
                ["WEEK", "1", "1", "1", "1", "1", "1", "1", "20261201", "20270131"],
                ["BADDATES", "1", "1", "1", "1", "1", "1", "1", "", "20270131"],
            ]
        ),
        "calendar_dates.txt": _csv(
            [
                ["service_id", "exception_type", "date"],
                ["EXTRA", "1", "20261227"],
                ["BAD", "9", "20261227"],
                ["BAD2", "1", ""],
            ]
        ),
    }
    with ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)


def test_weird_feed_builds(tmp_path) -> None:
    """A feed with odd rows still produces a correct index."""
    feed = tmp_path / "weird.zip"
    _write_weird_feed(feed)
    assert read_feed_version(feed) == ""
    out = tmp_path / "weird.sqlite"
    # Use the existing fixture builder by passing the weird feed for both keys
    # to also exercise duplicate service keys across feeds.
    meta = build_point_index({"rv": feed}, 48.0, 11.02, 150.0, out)
    assert meta.trip_count == 2
    # S_NODIST, S_ZERO, S_ONE, S_SINGLE and the 55 batch shapes (S_INVALID is far).
    assert meta.shape_count == 59
    assert meta.feed_version == ""

    conn = sqlite3.connect(out)
    try:
        trips = load_trips_for_services(conn, {"rv:WEEK"})
        assert set(trips) == {"rv:T_ODD", "rv:T_VERTEX"}
        odd = trips["rv:T_ODD"]
        assert odd.line == "RE1"
        assert odd.operator == "DB Regio AG Test"
        # A dep = 08:00 after fallback, B dep = 08:05, C arr = 08:10.
        # Fallback crossing distance is ~1486 m between 744 and 2232.
        assert 29100 < odd.pass_secs < 29400
        vertex = trips["rv:T_VERTEX"]
        assert vertex.line == "Zug"
        assert vertex.category_group == "other"
        assert vertex.operator == "Unbekannt"
        assert vertex.pass_secs == 32400  # 09:00 at the vertex
        assert vertex.origin == "OnTarget"
        assert vertex.destination == "Delta"

        calendar = load_calendar(conn)
        assert calendar.is_active("rv:WEEK", date(2026, 12, 27))
        assert "rv:BADDATES" not in calendar.rules
        assert "rv:EXTRA" in calendar.exceptions
        assert "rv:BAD" not in calendar.exceptions
        assert "rv:BAD2" not in calendar.exceptions

        assert load_trips_for_services(conn, {"does-not-exist"}) == {}
        assert load_trips_for_services(conn, set()) == {}
        # Loading without stops still returns trip records.
        no_stops = load_trips_for_services(conn, {"rv:WEEK"}, with_stops=False)
        assert no_stops["rv:T_ODD"].stops == ()
    finally:
        conn.close()


def test_chunking_and_helpers(tmp_path) -> None:
    """Chunking, missing-file handling and failure cleanup work."""
    chunks = list(_chunks([str(i) for i in range(401)], size=400))
    assert [len(c) for c in chunks] == [400, 1]
    assert list(_chunks([], size=2)) == []

    # Removing a non-existent index is a no-op.
    remove_index(tmp_path / "missing.sqlite")
    assert isinstance(utc_now_iso(), str)

    # A corrupt ZIP fails cleanly and leaves no temporary database behind.
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    out = tmp_path / "failed.sqlite"
    with pytest.raises(BadZipFile):
        build_point_index({"rv": bad}, 48.0, 11.02, 150.0, out)
    assert not out.exists()
    assert not (tmp_path / "failed.building").exists()

    # A feed with no matching shapes or trips returns zero counts.
    empty_feed = tmp_path / "empty.zip"
    with ZipFile(empty_feed, "w") as zf:
        zf.writestr("shapes.txt", _csv([["shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence", "shape_dist_traveled"], ["FAR", "10.0", "10.0", "0", "0"]]))
        zf.writestr("trips.txt", _csv([["route_id", "service_id", "shape_id", "trip_id"]]))
        zf.writestr("stops.txt", _csv([["stop_name", "stop_id", "stop_lat", "stop_lon"]]))
        zf.writestr("routes.txt", _csv([["route_long_name", "route_short_name", "agency_id", "route_type", "route_id"]]))
        zf.writestr("agency.txt", _csv([["agency_id", "agency_name"]]))
        zf.writestr("calendar.txt", _csv([["service_id", "monday", "start_date", "end_date"]]))
        zf.writestr("calendar_dates.txt", _csv([["service_id", "exception_type", "date"]]))
        zf.writestr("stop_times.txt", _csv([["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence", "shape_dist_traveled"]]))
    out2 = tmp_path / "empty.sqlite"
    meta = build_point_index({"rv": empty_feed}, 48.0, 11.02, 150.0, out2)
    assert meta.trip_count == 0 and meta.shape_count == 0
    conn = sqlite3.connect(out2)
    try:
        assert read_meta(conn).trip_count == 0
    finally:
        conn.close()
