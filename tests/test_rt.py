"""Tests for GTFS-Realtime parsing and delay interpolation."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from custom_components.railradar.gtfs_rt import (
    crossing_estimate,
    effective_stop_times,
    is_trip_cancelled,
    parse_feed,
)
from custom_components.railradar.gtfs_static import load_trips_for_services

MIDNIGHT = datetime(2026, 12, 27, 0, 0, tzinfo=UTC).timestamp()


def _trips(index_path):
    conn = sqlite3.connect(index_path)
    try:
        return load_trips_for_services(conn, {"rv:WEEK", "fv:WEEK"})
    finally:
        conn.close()


def test_parse_feed(rt_feed, rt_payload) -> None:
    """The protobuf feed is parsed into typed updates."""
    assert rt_feed.entity_count == 3
    assert set(rt_feed.trips) == {"T_RE", "T_S", "T_ICE"}
    re_update = rt_feed.trips["T_RE"]
    assert re_update.stop_updates[0].stop_sequence == 1
    assert re_update.stop_updates[0].arrival_delay == 60
    assert re_update.stop_updates[0].departure_delay == 80
    assert rt_feed.trips["T_ICE"].trip_delay is None
    assert is_trip_cancelled(rt_feed.trips["T_S"])
    assert not is_trip_cancelled(rt_feed.trips["T_RE"])
    assert parse_feed(rt_payload).trips["T_ICE"].stop_updates[1].arrival_delay == 60


def test_effective_stop_times_interpolates(index_path, rt_feed) -> None:
    """Delays are interpolated for stops without an explicit update."""
    trip = _trips(index_path)["rv:T_RE"]
    effective = effective_stop_times(trip, rt_feed.trips["T_RE"], MIDNIGHT)
    # A has no explicit update: arrival uses the first arrival anchor (+60 s),
    # departure uses the first departure anchor (+80 s).
    assert effective[0] == (trip.stops[0].arr_secs + 60, trip.stops[0].dep_secs + 80)
    # B has explicit arrival +60 and departure +80.
    assert effective[1] == (trip.stops[1].arr_secs + 60, trip.stops[1].dep_secs + 80)
    # C has explicit arrival +120 and departure +140.
    assert effective[2] == (trip.stops[2].arr_secs + 120, trip.stops[2].dep_secs + 140)
    # D has no explicit update: arrival uses the last arrival anchor (+120 s),
    # departure uses the last departure anchor (+140 s).
    assert effective[3] == (trip.stops[3].arr_secs + 120, trip.stops[3].dep_secs + 140)
    # Without realtime data the schedule is returned unchanged.
    assert effective_stop_times(trip, None, MIDNIGHT) == [
        (stop.arr_secs, stop.dep_secs) for stop in trip.stops
    ]


def test_crossing_estimate(index_path, rt_feed) -> None:
    """The crossing estimate interpolates between the surrounding stops."""
    trips = _trips(index_path)
    # RE1: effective B dep = 08:10:20, effective C arr = 08:22:00.
    # Crossing fraction 0.5 -> 08:16:10, i.e. +100 s vs. 08:14:30.
    delay, cancelled, realtime, est = crossing_estimate(
        trips["rv:T_RE"], rt_feed.trips["T_RE"], MIDNIGHT
    )
    assert cancelled is False
    assert realtime is True
    assert delay == 100
    assert est == 29670 + 100
    # ICE: every stop +60 s -> crossing +60 s.
    delay, cancelled, realtime, est = crossing_estimate(
        trips["fv:T_ICE"], rt_feed.trips["T_ICE"], MIDNIGHT
    )
    assert delay == 60
    assert est == 36480 + 60
    # Cancelled S-Bahn.
    delay, cancelled, realtime, est = crossing_estimate(
        trips["rv:T_S"], rt_feed.trips["T_S"], MIDNIGHT
    )
    assert cancelled is True
    # Without realtime data: schedule only.
    assert crossing_estimate(trips["rv:T_RE"], None, MIDNIGHT) == (
        0,
        False,
        False,
        29670,
    )


def test_crossing_estimate_trip_delay_fallback(index_path) -> None:
    """A trip-level delay is used when no stop updates exist."""
    from custom_components.railradar.models import RtTripUpdate

    trip = _trips(index_path)["fv:T_ICE"]
    rt_trip = RtTripUpdate(
        trip_id="T_ICE",
        route_id=None,
        start_date=None,
        start_time=None,
        schedule_relationship=0,
        trip_delay=300,
        timestamp=None,
        stop_updates=(),
    )
    delay, cancelled, realtime, est = crossing_estimate(trip, rt_trip, MIDNIGHT)
    assert delay == 300
    assert est == 36480 + 300
    assert cancelled is False
    assert realtime is True


def test_parse_feed_ignores_non_trip_entities() -> None:
    """Alert-only entities and trip updates without trip_id are skipped."""
    from google.transit import gtfs_realtime_pb2 as pb

    msg = pb.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    entity = msg.entity.add()
    entity.id = "alert"
    entity.alert.header_text.translation.add().text = "Störung"
    entity = msg.entity.add()
    entity.id = "no-trip-id"
    entity.trip_update.trip.route_id = "R"
    entity = msg.entity.add()
    entity.id = "ok"
    entity.trip_update.trip.trip_id = "T_OK"
    feed = parse_feed(msg.SerializeToString())
    assert feed.entity_count == 3
    assert set(feed.trips) == {"T_OK"}
    assert feed.timestamp is None


def test_time_based_delay_and_field_fallbacks(index_path) -> None:
    """Stop updates may carry absolute times or only one event side."""
    from google.transit import gtfs_realtime_pb2 as pb

    trip = _trips(index_path)["rv:T_RE"]
    msg = pb.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    entity = msg.entity.add()
    entity.id = "time-based"
    tu = entity.trip_update
    tu.trip.trip_id = "T_RE"
    for seq in (1, 2):
        stu = tu.stop_time_update.add()
        stu.stop_sequence = seq
        stop = trip.stops[seq]
        # Arrival has only an absolute time (+30 s), departure has a delay.
        stu.arrival.time = int(MIDNIGHT + stop.arr_secs + 30)
        stu.departure.delay = 80 if seq == 1 else 140
    feed = parse_feed(msg.SerializeToString())
    rt_trip = feed.trips["T_RE"]
    assert rt_trip.stop_updates[0].arrival_delay is None
    assert rt_trip.stop_updates[0].arrival_time == int(MIDNIGHT + trip.stops[1].arr_secs + 30)
    effective = effective_stop_times(trip, rt_trip, MIDNIGHT)
    assert effective[1] == (trip.stops[1].arr_secs + 30, trip.stops[1].dep_secs + 80)
    assert effective[2] == (trip.stops[2].arr_secs + 30, trip.stops[2].dep_secs + 140)

    # Matching by stop_id and fallback between arrival/departure delays.
    msg2 = pb.FeedMessage()
    msg2.header.gtfs_realtime_version = "2.0"
    entity2 = msg2.entity.add()
    entity2.id = "by-stop-id"
    tu = entity2.trip_update
    tu.trip.trip_id = "T_RE"
    stu = tu.stop_time_update.add()
    stu.stop_id = "B"
    stu.departure.delay = 60  # arrival falls back to departure
    stu2 = tu.stop_time_update.add()
    stu2.stop_id = "C"
    stu2.arrival.delay = 120  # departure falls back to arrival
    stu3 = tu.stop_time_update.add()
    stu3.stop_id = "UNKNOWN"
    stu3.arrival.delay = 999
    rt_trip2 = parse_feed(msg2.SerializeToString()).trips["T_RE"]
    effective2 = effective_stop_times(trip, rt_trip2, MIDNIGHT)
    assert effective2[1] == (trip.stops[1].arr_secs + 60, trip.stops[1].dep_secs + 60)
    assert effective2[2] == (trip.stops[2].arr_secs + 120, trip.stops[2].dep_secs + 120)
    delay, cancelled, realtime, est = crossing_estimate(trip, rt_trip2, MIDNIGHT)
    assert cancelled is False and realtime is True
    assert delay == 90
    assert est == pytest.approx(29670 + 90, abs=1)


def test_updates_without_delays_use_default(index_path) -> None:
    """Updates with no usable delay fall back to the trip delay or zero."""
    from custom_components.railradar.models import RtStopUpdate, RtTripUpdate

    trip = _trips(index_path)["rv:T_RE"]
    updates = (
        RtStopUpdate(1, None, None, None, None, None, 0),
        RtStopUpdate(2, None, None, None, None, None, 1),
    )
    rt_trip = RtTripUpdate(
        trip_id="T_RE",
        route_id=None,
        start_date=None,
        start_time=None,
        schedule_relationship=0,
        trip_delay=None,
        timestamp=None,
        stop_updates=updates,
    )
    assert not is_trip_cancelled(rt_trip)
    effective = effective_stop_times(trip, rt_trip, MIDNIGHT)
    assert effective == [(stop.arr_secs, stop.dep_secs) for stop in trip.stops]
    assert crossing_estimate(trip, rt_trip, MIDNIGHT)[0] == 0


def test_crossing_estimate_missing_anchor(index_path) -> None:
    """If anchor stop sequences are absent, the trip-level delay is used."""
    from dataclasses import replace

    from custom_components.railradar.models import RtTripUpdate

    trip = replace(_trips(index_path)["rv:T_RE"], prev_seq=99)
    rt_trip = RtTripUpdate("T_RE", None, None, None, 0, 45, None, ())
    delay, cancelled, realtime, est = crossing_estimate(trip, rt_trip, MIDNIGHT)
    assert (delay, cancelled, realtime) == (45, False, True)
    assert est == trip.pass_secs + 45


def test_effective_stop_times_interpolates_between_anchors(index_path) -> None:
    """Delays between two updated stops are interpolated linearly."""
    from custom_components.railradar.models import RtStopUpdate, RtTripUpdate

    trip = _trips(index_path)["rv:T_RE"]
    rt_trip = RtTripUpdate(
        trip_id="T_RE",
        route_id=None,
        start_date=None,
        start_time=None,
        schedule_relationship=0,
        trip_delay=None,
        timestamp=None,
        stop_updates=(
            RtStopUpdate(0, None, 0, 0, None, None, 0),
            RtStopUpdate(3, None, 300, 300, None, None, 0),
        ),
    )
    effective = effective_stop_times(trip, rt_trip, MIDNIGHT)
    b_arr_delay = effective[1][0] - trip.stops[1].arr_secs
    c_dep_delay = effective[2][1] - trip.stops[2].dep_secs
    assert 70 < b_arr_delay < 100
    assert 200 < c_dep_delay < 230
    delay, cancelled, realtime, est = crossing_estimate(trip, rt_trip, MIDNIGHT)
    assert cancelled is False and realtime is True
    assert 130 < delay < 170
    assert est == pytest.approx(trip.pass_secs + delay, abs=1)


def test_partial_skipped_stop_does_not_cancel_whole_trip(index_path) -> None:
    """A single skipped stop only cancels the trip if every stop is covered."""
    from custom_components.railradar.models import RtStopUpdate, RtTripUpdate

    trip = _trips(index_path)["rv:T_RE"]
    partial = RtTripUpdate(
        trip_id="T_RE",
        route_id=None,
        start_date=None,
        start_time=None,
        schedule_relationship=0,
        trip_delay=None,
        timestamp=None,
        stop_updates=(RtStopUpdate(1, None, None, None, None, None, 1),),
    )
    assert is_trip_cancelled(partial, trip) is False
    assert crossing_estimate(trip, partial, MIDNIGHT)[1] is False

    all_skipped = RtTripUpdate(
        trip_id="T_RE",
        route_id=None,
        start_date=None,
        start_time=None,
        schedule_relationship=0,
        trip_delay=None,
        timestamp=None,
        stop_updates=tuple(
            RtStopUpdate(stop.seq, None, None, None, None, None, 1)
            for stop in trip.stops
        ),
    )
    assert is_trip_cancelled(all_skipped, trip) is True
    assert crossing_estimate(trip, all_skipped, MIDNIGHT)[1] is True
