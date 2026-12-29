"""Tests for passage computation and live map positions."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from custom_components.railradar.passages import (
    compute_passages,
    compute_positions,
)


def _compute(index_path, now, horizon, categories, rt_feed):
    conn = sqlite3.connect(index_path)
    try:
        return compute_passages(conn, now, horizon, set(categories), rt_feed)
    finally:
        conn.close()


def test_upcoming_with_realtime(index_path, rt_feed) -> None:
    """Passages are sorted, cancelled trips removed and delays applied."""
    now = datetime(2026, 12, 27, 7, 10, tzinfo=UTC)
    passages = _compute(
        index_path, now, 180, {"regional", "sbahn", "long_distance"}, rt_feed
    )
    assert [p.line for p in passages] == ["RE1", "RE1", "ICE 99"]
    # The EXTRA trip is added by a calendar exception and has no RT update.
    extra, re1, ice = passages
    assert extra.trip_key == "rv:T_EXTRA"
    assert extra.realtime is False
    assert extra.data_source == "schedule"
    assert extra.delay_seconds == 0
    assert extra.estimated == datetime(2026, 12, 27, 7, 14, 30, tzinfo=UTC)
    # RE1 is delayed by 100 s at the crossing.
    assert re1.trip_key == "rv:T_RE"
    assert re1.realtime is True
    assert re1.data_source == "gtfs-rt"
    assert re1.delay_seconds == 100
    assert re1.planned == datetime(2026, 12, 27, 7, 14, 30, tzinfo=UTC)
    assert re1.estimated == datetime(2026, 12, 27, 7, 16, 10, tzinfo=UTC)
    assert re1.direction == "E"
    assert re1.category_group == "regional"
    assert re1.operator == "DB Regio AG Test"
    # ICE is delayed by 60 s.
    assert ice.trip_key == "fv:T_ICE"
    assert ice.delay_seconds == 60
    assert ice.estimated == datetime(2026, 12, 27, 9, 9, tzinfo=UTC)
    assert ice.origin == "Alpha"
    assert ice.destination == "Delta"
    assert re1.as_dict()["line"] == "RE1"


def test_schedule_only_without_rt(index_path) -> None:
    """Without realtime data only the schedule is used."""
    now = datetime(2026, 12, 27, 7, 10, tzinfo=UTC)
    passages = _compute(index_path, now, 180, {"regional"}, None)
    # EXTRA and the cancelled S-Bahn have the same planned time; only EXTRA
    # remains. RE1 is regional too; ICE is filtered out.
    assert [p.line for p in passages] == ["RE1", "RE1"]
    assert {p.trip_key for p in passages} == {"rv:T_EXTRA", "rv:T_RE"}
    assert all(p.realtime is False for p in passages)
    assert all(p.delay_seconds == 0 for p in passages)


def test_horizon_and_past_filter(index_path, rt_feed) -> None:
    """Only passages inside the look-ahead window are returned."""
    early = datetime(2026, 12, 27, 6, 0, tzinfo=UTC)
    passages = _compute(
        index_path, early, 80, {"regional", "sbahn", "long_distance"}, rt_feed
    )
    # Both regional trains pass around 07:14-07:16 UTC, inside the 80 minute
    # window; the ICE at 09:09 UTC is outside.
    assert [p.line for p in passages] == ["RE1", "RE1"]
    assert {p.trip_key for p in passages} == {"rv:T_EXTRA", "rv:T_RE"}
    late = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    passages = _compute(
        index_path, late, 30, {"regional", "sbahn", "long_distance"}, rt_feed
    )
    assert [p.line for p in passages] == ["ICE 99"]


def test_positions(index_path, rt_feed) -> None:
    """Map positions are interpolated along the route."""
    now = datetime(2026, 12, 27, 7, 11, tzinfo=UTC)
    conn = sqlite3.connect(index_path)
    try:
        passages = compute_passages(
            conn, now, 180, {"regional", "sbahn", "long_distance"}, rt_feed
        )
        positions = compute_positions(
            conn,
            passages,
            now,
            point_lat=48.0,
            point_lon=11.02,
            map_radius_km=20,
            max_trains=10,
            rt_feed=rt_feed,
        )
    finally:
        conn.close()
    by_key = {p.entity_key: p for p in positions}
    re_key = "rv:T_RE:2026-12-27"
    assert re_key in by_key
    re_pos = by_key[re_key]
    assert re_pos.status == "en_route"
    assert re_pos.latitude == 48.0
    assert 11.010 < re_pos.longitude < 11.013
    assert re_pos.next_stop == "Gamma"
    assert re_pos.distance_to_point_km < 1.0
    attrs = re_pos.as_attributes()
    assert attrs["gps"] is False
    assert attrs["line"] == "RE1"
    assert "latitude" in attrs
    # ICE has not departed yet at 08:11 local (scheduled 10:00).
    assert "fv:T_ICE:2026-12-27" not in by_key


def test_positions_limits(index_path, rt_feed) -> None:
    """Radius and maximum count limit map markers."""
    now = datetime(2026, 12, 27, 7, 11, tzinfo=UTC)
    conn = sqlite3.connect(index_path)
    try:
        passages = compute_passages(
            conn, now, 180, {"regional", "sbahn", "long_distance"}, rt_feed
        )
        assert (
            compute_positions(
                conn,
                passages,
                now,
                point_lat=48.0,
                point_lon=11.02,
                map_radius_km=0,
                max_trains=10,
                rt_feed=rt_feed,
            )
            == []
        )
        tiny = compute_positions(
            conn,
            passages,
            now,
            point_lat=48.0,
            point_lon=11.02,
            map_radius_km=0.01,
            max_trains=10,
            rt_feed=rt_feed,
        )
        assert all(p.distance_to_point_km <= 0.01 for p in tiny)
        limited = compute_positions(
            conn,
            passages,
            now,
            point_lat=48.0,
            point_lon=11.02,
            map_radius_km=20,
            max_trains=1,
            rt_feed=rt_feed,
        )
        assert len(limited) == 1
        # A train that already arrived (or whose service is over) is not shown.
        late = datetime(2026, 12, 27, 9, 30, tzinfo=UTC)
        passages_late = compute_passages(
            conn, late, 180, {"regional", "sbahn", "long_distance"}, rt_feed
        )
        pos_late = compute_positions(
            conn,
            passages_late,
            late,
            point_lat=48.0,
            point_lon=11.02,
            map_radius_km=20,
            max_trains=10,
            rt_feed=rt_feed,
        )
        assert pos_late == []
    finally:
        conn.close()


def test_passages_edge_cases(index_path, rt_feed) -> None:
    """Naive datetimes, boarding trains, missing shapes and empty shapes."""
    from dataclasses import replace

    from custom_components.railradar.models import Crossing, ShapeRecord
    from custom_components.railradar.passages import compute_map_position

    # Naive datetime is treated as UTC.
    naive_now = datetime(2026, 12, 27, 7, 10)
    passages = _compute(index_path, naive_now, 180, {"regional", "sbahn", "long_distance"}, rt_feed)
    assert len(passages) == 3

    conn = sqlite3.connect(index_path)
    try:
        # ICE at 10:00 local (09:00 UTC): boarding shortly before departure.
        boarding_now = datetime(2026, 12, 27, 8, 56, tzinfo=UTC)
        boarding = compute_passages(
            conn, boarding_now, 180, {"long_distance"}, rt_feed
        )
        ice = boarding[0]
        assert ice.trip_key == "fv:T_ICE"
        from custom_components.railradar.gtfs_static import load_shape

        shape_data = load_shape(conn, ice.trip.shape_id)
        assert shape_data is not None
        shape = ShapeRecord("FS1", tuple(shape_data[0]), shape_data[1])
        pos = compute_map_position(
            ice, shape, boarding_now, point_lat=48.0, point_lon=11.02, map_radius_km=20, rt_feed=rt_feed
        )
        assert pos is not None and pos.status == "boarding"
        # Same train, but the map radius is too small for its origin.
        assert (
            compute_map_position(
                ice, shape, boarding_now, point_lat=48.0, point_lon=12.0, map_radius_km=5, rt_feed=rt_feed
            )
            is None
        )
        # A trip with fewer than two stops is ignored.
        broken = replace(ice, trip=replace(ice.trip, stops=()))
        assert (
            compute_map_position(
                broken, shape, boarding_now, point_lat=48.0, point_lon=11.02, map_radius_km=20
            )
            is None
        )
        # After arrival there is no marker.
        after_arrival = datetime(2026, 12, 27, 9, 25, tzinfo=UTC)
        assert (
            compute_map_position(
                ice, shape, after_arrival, point_lat=48.0, point_lon=11.02, map_radius_km=20, rt_feed=rt_feed
            )
            is None
        )
        # A missing shape row is skipped during position computation.
        normal_now = datetime(2026, 12, 27, 7, 11, tzinfo=UTC)
        normal = compute_passages(
            conn, normal_now, 180, {"regional", "sbahn", "long_distance"}, rt_feed
        )
        # Empty shape geometry cannot produce an en-route position.
        assert (
            compute_map_position(
                normal[0],
                ShapeRecord("S1", (), Crossing(0, 48.0, 11.0, 90.0)),
                normal_now,
                point_lat=48.0,
                point_lon=11.02,
                map_radius_km=20,
                rt_feed=rt_feed,
            )
            is None
        )
        missing_shape = replace(
            normal[0], trip=replace(normal[0].trip, shape_id="does-not-exist")
        )
        assert (
            compute_positions(
                conn,
                [missing_shape],
                normal_now,
                point_lat=48.0,
                point_lon=11.02,
                map_radius_km=20,
                max_trains=5,
                rt_feed=rt_feed,
            )
            == []
        )
        # A train dwelling at a stop gets a bearing from the next segment.
        dwell_now = datetime(2026, 12, 27, 7, 10, 30, tzinfo=UTC)
        dwell_passages = compute_passages(
            conn, dwell_now, 180, {"regional"}, rt_feed
        )
        re1 = dwell_passages[0]
        re_shape_data = load_shape(conn, re1.trip.shape_id)
        assert re_shape_data is not None
        re_pos = compute_map_position(
            re1,
            ShapeRecord("S1", tuple(re_shape_data[0]), re_shape_data[1]),
            dwell_now,
            point_lat=48.0,
            point_lon=11.02,
            map_radius_km=20,
            rt_feed=rt_feed,
        )
        assert re_pos is not None and re_pos.bearing is not None
    finally:
        conn.close()


def test_recently_passed_window(index_path, rt_feed) -> None:
    """Trains are kept with passed=True for the configured past window."""
    conn = sqlite3.connect(index_path)
    try:
        # At 07:16:00 UTC the EXTRA train (estimated 07:14:30) passed 90 s ago.
        now = datetime(2026, 12, 27, 7, 16, 0, tzinfo=UTC)
        without_past = compute_passages(
            conn, now, 180, {"regional", "sbahn", "long_distance"}, rt_feed
        )
        assert [p.trip_key for p in without_past] == ["rv:T_RE", "fv:T_ICE"]
        assert all(p.passed is False for p in without_past)

        with_past = compute_passages(
            conn,
            now,
            180,
            {"regional", "sbahn", "long_distance"},
            rt_feed,
            past_minutes=3,
        )
        by_key = {p.trip_key: p for p in with_past}
        assert set(by_key) == {"rv:T_EXTRA", "rv:T_RE", "fv:T_ICE"}
        assert by_key["rv:T_EXTRA"].passed is True
        assert by_key["rv:T_EXTRA"].as_dict()["passed"] is True
        assert by_key["rv:T_RE"].passed is False
        # The flag survives the position computation: only upcoming trains
        # are passed into compute_positions by the coordinator.
        assert with_past[0].trip_key == "rv:T_EXTRA"
    finally:
        conn.close()


def test_positions_keep_passed_trains_with_priority(index_path, rt_feed) -> None:
    """Passed trains keep a map marker with status passed; upcoming come first."""
    import sqlite3 as sql

    from custom_components.railradar.passages import compute_positions

    conn = sql.connect(index_path)
    try:
        # 07:16:00 UTC: EXTRA passed 90 s ago, RE1 passes in 10 s, ICE later.
        now = datetime(2026, 12, 27, 7, 16, tzinfo=UTC)
        passages = compute_passages(
            conn,
            now,
            180,
            {"regional", "sbahn", "long_distance"},
            rt_feed,
            past_minutes=10,
        )
        assert [p.trip_key for p in passages if p.passed] == ["rv:T_EXTRA"]
        positions = compute_positions(
            conn,
            passages,
            now,
            point_lat=48.0,
            point_lon=11.02,
            map_radius_km=20,
            max_trains=10,
            rt_feed=rt_feed,
        )
        by_key = {p.passage.trip_key: p for p in positions}
        assert "rv:T_EXTRA" in by_key
        passed = by_key["rv:T_EXTRA"]
        assert passed.passed is True
        assert passed.status == "passed"
        attrs = passed.as_attributes()
        assert attrs["passed"] is True
        assert attrs["train_status"] == "passed"
        assert attrs["line"] == "RE1"
        assert passed.longitude > 11.02  # marker moved beyond the crossing
        assert by_key["rv:T_RE"].passed is False
        assert by_key["rv:T_RE"].status in {"en_route", "approaching"}
        # Upcoming trains are listed first.
        assert positions[0].passage.trip_key == "rv:T_RE"
        # With a limit of 1, the passed marker never displaces an upcoming one.
        limited = compute_positions(
            conn,
            passages,
            now,
            point_lat=48.0,
            point_lon=11.02,
            map_radius_km=20,
            max_trains=1,
            rt_feed=rt_feed,
        )
        assert [p.passage.trip_key for p in limited] == ["rv:T_RE"]

        # Within the 30 s grace the passage still counts as upcoming, but the
        # marker is already marked passed once the estimated time is over.
        grace_now = datetime(2026, 12, 27, 7, 14, 45, tzinfo=UTC)
        grace_passages = compute_passages(
            conn,
            grace_now,
            180,
            {"regional"},
            rt_feed,
        )
        extra = next(p for p in grace_passages if p.trip_key == "rv:T_EXTRA")
        assert extra.passed is False
        grace_positions = compute_positions(
            conn,
            grace_passages,
            grace_now,
            point_lat=48.0,
            point_lon=11.02,
            map_radius_km=20,
            max_trains=10,
            rt_feed=rt_feed,
        )
        grace_extra = next(
            p for p in grace_positions if p.passage.trip_key == "rv:T_EXTRA"
        )
        assert grace_extra.passed is True
        assert grace_extra.status == "passed"
    finally:
        conn.close()


def test_map_passed_window(index_path, rt_feed) -> None:
    """The map window is independent from the recently_passed list window."""
    from custom_components.railradar.coordinator import compute_from_index

    later = datetime(2026, 12, 27, 7, 18, 30, tzinfo=UTC)
    # EXTRA passed at 07:14:30, i.e. 4 minutes ago: outside the 3 minute list
    # window but inside the 10 minute map window.
    _, passages, positions = compute_from_index(
        index_path,
        later,
        latitude=48.0,
        longitude=11.02,
        horizon_minutes=180,
        categories={"regional", "sbahn", "long_distance"},
        map_radius_km=20,
        max_map_trains=10,
        rt_feed=rt_feed,
        recently_passed_minutes=3,
        map_passed_minutes=10,
    )
    assert "rv:T_EXTRA" in {p.trip_key for p in passages if p.passed}
    assert "rv:T_EXTRA" in {p.passage.trip_key for p in positions}
    passed = next(p for p in positions if p.passage.trip_key == "rv:T_EXTRA")
    assert passed.passed is True and passed.status == "passed"

    # Map window 0: the passed train is not on the map even though it is in
    # the corridor's past window.
    _, _passages0, positions0 = compute_from_index(
        index_path,
        later,
        latitude=48.0,
        longitude=11.02,
        horizon_minutes=180,
        categories={"regional", "sbahn", "long_distance"},
        map_radius_km=20,
        max_map_trains=10,
        rt_feed=rt_feed,
        recently_passed_minutes=3,
        map_passed_minutes=0,
    )
    assert "rv:T_EXTRA" not in {p.passage.trip_key for p in positions0}


def test_dwelling_train_uses_current_stop_bearing() -> None:
    """A dwelling marker derives its bearing from the current stop, not the origin."""
    from datetime import date
    from zoneinfo import ZoneInfo

    from custom_components.railradar.models import (
        Crossing,
        Passage,
        ShapeRecord,
        StopTime,
        TripRecord,
    )
    from custom_components.railradar.passages import compute_map_position

    midnight = datetime(2026, 12, 27, tzinfo=ZoneInfo("Europe/Berlin")).timestamp()
    stops = (
        StopTime(0, "A", "Alpha", 48.0, 11.0, 0, 0, 0),
        StopTime(1, "B", "Beta", 48.0, 11.01, 1000, 2000, 750),
        StopTime(2, "C", "Gamma", 48.01, 11.01, 3000, 3000, 1860),
    )
    crossing = Crossing(750, 48.0, 11.01, 90)
    trip = TripRecord(
        trip_key="rv:T_BEND",
        feed="rv",
        trip_id="T_BEND",
        service_key="WEEK",
        shape_id="BEND",
        line="RE1",
        category="RE",
        category_group="regional",
        operator="DB",
        route_type=2,
        crossing=crossing,
        pass_secs=2500,
        prev_seq=1,
        next_seq=2,
        prev_dep_secs=2000,
        next_arr_secs=3000,
        origin="Alpha",
        destination="Gamma",
        stops=stops,
    )
    planned = datetime.fromtimestamp(midnight + 2500, tz=UTC)
    passage = Passage(
        trip_key=trip.trip_key,
        feed=trip.feed,
        trip_id=trip.trip_id,
        service_date=date(2026, 12, 27),
        line=trip.line,
        category=trip.category,
        category_group=trip.category_group,
        operator=trip.operator,
        origin=trip.origin,
        destination=trip.destination,
        bearing=90.0,
        direction="E",
        planned=planned,
        estimated=planned,
        delay_seconds=0,
        cancelled=False,
        realtime=False,
        data_source="schedule",
        trip=trip,
    )
    shape = ShapeRecord(
        "BEND",
        ((48.0, 11.0, 0.0), (48.0, 11.01, 750.0), (48.01, 11.01, 1860.0)),
        crossing,
    )
    now = datetime.fromtimestamp(midnight + 1500, tz=UTC)
    position = compute_map_position(
        passage,
        shape,
        now,
        point_lat=48.005,
        point_lon=11.01,
        map_radius_km=20,
    )
    assert position is not None
    assert position.status == "at_stop"
    assert position.next_stop == "Gamma"
    # The outgoing segment points north; the old bug used the origin segment (east).
    assert position.bearing == pytest.approx(0.0, abs=1.0)


def test_tick_positions_uses_cache_without_database(index_path, rt_feed) -> None:
    """With every shape cached, a map tick does not open the index database."""
    from pathlib import Path

    from custom_components.railradar.coordinator import (
        compute_from_index,
        compute_tick_positions,
    )

    now = datetime(2026, 12, 27, 7, 11, tzinfo=UTC)
    cache = {}
    _, passages, positions = compute_from_index(
        index_path,
        now,
        latitude=48.0,
        longitude=11.02,
        horizon_minutes=180,
        categories={"regional", "sbahn", "long_distance"},
        map_radius_km=20,
        max_map_trains=10,
        rt_feed=rt_feed,
        shape_cache=cache,
    )
    assert cache and positions
    tick = compute_tick_positions(
        Path("/nonexistent/railradar/index.sqlite"),
        passages,
        cache,
        now,
        latitude=48.0,
        longitude=11.02,
        map_radius_km=20,
        max_map_trains=10,
        map_passed_minutes=10,
        rt_feed=rt_feed,
    )
    assert {p.entity_key for p in tick} == {p.entity_key for p in positions}
