"""GTFS-Realtime parsing and delay interpolation for RailRadar.

The free DELFI feed contains trip updates with delays per stop. RailRadar
needs two things from it:

1. ``effective_stop_times``: scheduled arrival/departure times plus a delay
   for every stop of a trip. Delays from updated stops are interpolated
   linearly by scheduled time for stops without their own update; without
   any stop updates the optional trip-level ``delay`` is used.
2. ``crossing_estimate``: the delay at the point between the previous and
   next stop. It interpolates the *effective* departure of the previous stop
   and arrival of the next stop at the crossing fraction, which also covers
   trains that do not stop at the point.

Absolute times in updates (``arrival.time``/``departure.time``) are converted
to delays when no explicit ``delay`` field is present, as permitted by GTFS-RT.
A trip is treated as cancelled when the trip itself is marked cancelled/deleted
or when all reported stops are skipped. The parser is synchronous and runs in
the executor; the protobuf dependency is imported lazily so diagnostics and
unit tests can load the module without it.
"""

from __future__ import annotations

import logging

from .models import RtFeed, RtStopUpdate, RtTripUpdate, TripRecord

_LOGGER = logging.getLogger(__name__)

# GTFS-Realtime TripDescriptor.ScheduleRelationship
TRIP_SCHEDULED = 0
TRIP_ADDED = 1
TRIP_UNSCHEDULED = 2
TRIP_CANCELED = 3
TRIP_DUPLICATED = 5
TRIP_DELETED = 6

# GTFS-Realtime StopTimeUpdate.ScheduleRelationship
STOP_SCHEDULED = 0
STOP_SKIPPED = 1
STOP_NO_DATA = 2
STOP_UNSCHEDULED = 3


def parse_feed(payload: bytes) -> RtFeed:
    """Parse a GTFS-Realtime protobuf ``FeedMessage``.

    Runs synchronously and is expected to be called in an executor thread.
    """
    # Imported lazily so the integration can still load diagnostics/tests even
    # if the optional parsing dependency is missing.
    from google.transit import gtfs_realtime_pb2 as pb

    message = pb.FeedMessage()
    message.ParseFromString(payload)
    trips: dict[str, RtTripUpdate] = {}
    entity_count = 0
    for entity in message.entity:
        entity_count += 1
        if not entity.HasField("trip_update"):
            continue
        tu = entity.trip_update
        trip_id = tu.trip.trip_id
        if not trip_id:
            continue
        stop_updates: list[RtStopUpdate] = []
        for stu in tu.stop_time_update:
            arrival = stu.arrival if stu.HasField("arrival") else None
            departure = stu.departure if stu.HasField("departure") else None
            stop_updates.append(
                RtStopUpdate(
                    stop_sequence=(
                        int(stu.stop_sequence) if stu.HasField("stop_sequence") else None
                    ),
                    stop_id=stu.stop_id or None,
                    arrival_delay=(
                        int(arrival.delay) if arrival is not None and arrival.HasField("delay") else None
                    ),
                    departure_delay=(
                        int(departure.delay)
                        if departure is not None and departure.HasField("delay")
                        else None
                    ),
                    arrival_time=(
                        int(arrival.time) if arrival is not None and arrival.HasField("time") else None
                    ),
                    departure_time=(
                        int(departure.time)
                        if departure is not None and departure.HasField("time")
                        else None
                    ),
                    schedule_relationship=int(stu.schedule_relationship),
                )
            )
        update = RtTripUpdate(
            trip_id=trip_id,
            route_id=tu.trip.route_id or None,
            start_date=tu.trip.start_date or None,
            start_time=tu.trip.start_time or None,
            schedule_relationship=int(tu.trip.schedule_relationship),
            trip_delay=int(tu.delay) if tu.HasField("delay") else None,
            timestamp=int(tu.timestamp) if tu.HasField("timestamp") else None,
            stop_updates=tuple(stop_updates),
        )
        existing = trips.get(trip_id)
        if existing is None or (update.timestamp or 0) >= (existing.timestamp or 0):
            trips[trip_id] = update
    timestamp = int(message.header.timestamp) if message.header.HasField("timestamp") else None
    return RtFeed(timestamp=timestamp, trips=trips, entity_count=entity_count)


def _event_delay(
    delay: int | None, absolute_time: int | None, scheduled_epoch: float | None
) -> int | None:
    if delay is not None:
        return delay
    if absolute_time is not None and scheduled_epoch is not None:
        return int(round(absolute_time - scheduled_epoch))
    return None


def _update_delay(
    update: RtStopUpdate,
    *,
    arrival: bool,
    scheduled_arr_epoch: float | None,
    scheduled_dep_epoch: float | None,
) -> int | None:
    """Extract the best delay for an arrival or departure update."""
    if arrival:
        primary = _event_delay(
            update.arrival_delay, update.arrival_time, scheduled_arr_epoch
        )
        if primary is not None:
            return primary
        return _event_delay(
            update.departure_delay, update.departure_time, scheduled_dep_epoch
        )
    primary = _event_delay(update.departure_delay, update.departure_time, scheduled_dep_epoch)
    if primary is not None:
        return primary
    return _event_delay(update.arrival_delay, update.arrival_time, scheduled_arr_epoch)


def _index_updates(trip: TripRecord, rt_trip: RtTripUpdate) -> dict[int, RtStopUpdate]:
    """Map stop updates to the stop index within the trip."""
    seq_to_index = {stop.seq: idx for idx, stop in enumerate(trip.stops)}
    stop_id_to_index: dict[str, int] = {}
    for idx, stop in enumerate(trip.stops):
        stop_id_to_index.setdefault(stop.stop_id, idx)
    mapped: dict[int, RtStopUpdate] = {}
    for update in rt_trip.stop_updates:
        mapped_idx: int | None = None
        if update.stop_sequence is not None:
            mapped_idx = seq_to_index.get(update.stop_sequence)
        if mapped_idx is None and update.stop_id:
            mapped_idx = stop_id_to_index.get(update.stop_id)
        if mapped_idx is None:
            continue
        previous = mapped.get(mapped_idx)
        if previous is None or (
            update.arrival_delay is not None or update.departure_delay is not None
        ):
            mapped[mapped_idx] = update
    return mapped


def effective_stop_times(
    trip: TripRecord, rt_trip: RtTripUpdate | None, midnight_epoch: float
) -> list[tuple[float, float]]:
    """Return effective ``(arrival, departure)`` seconds for every stop.

    Realtime delays at updated stops are interpolated linearly for stops
    without their own update. Without realtime data the scheduled times are
    returned unchanged.
    """
    scheduled = [(stop.arr_secs, stop.dep_secs) for stop in trip.stops]
    if rt_trip is None or not trip.stops:
        return scheduled
    updates = _index_updates(trip, rt_trip)
    if not updates and rt_trip.trip_delay is None:
        return scheduled

    default_delay = int(rt_trip.trip_delay or 0)
    n = len(trip.stops)
    arr_delay: list[int | None] = [None] * n
    dep_delay: list[int | None] = [None] * n
    for idx, update in updates.items():
        stop = trip.stops[idx]
        sched_arr = midnight_epoch + stop.arr_secs
        sched_dep = midnight_epoch + stop.dep_secs
        arr_delay[idx] = _update_delay(
            update,
            arrival=True,
            scheduled_arr_epoch=sched_arr,
            scheduled_dep_epoch=sched_dep,
        )
        dep_delay[idx] = _update_delay(
            update,
            arrival=False,
            scheduled_arr_epoch=sched_arr,
            scheduled_dep_epoch=sched_dep,
        )

    # Anchors for interpolation, sorted by scheduled time.
    anchors: list[tuple[float, int]] = []
    for idx in sorted(updates):
        stop = trip.stops[idx]
        dep_value = dep_delay[idx]
        if dep_value is not None:
            anchors.append((stop.dep_secs, dep_value))
    # Also use arrival anchors for the next stop. _update_delay always returns
    # an arrival delay when a departure delay is present, so arr_delay is set
    # for every stop that produced an anchor above.
    arrival_anchors: list[tuple[float, int]] = []
    for idx in sorted(updates):
        stop = trip.stops[idx]
        arr_value = arr_delay[idx]
        if arr_value is not None:
            arrival_anchors.append((stop.arr_secs, arr_value))

    def interpolate(anchors_: list[tuple[float, int]], time_secs: float) -> int:
        if not anchors_:
            return default_delay
        if time_secs <= anchors_[0][0]:
            return anchors_[0][1]
        if time_secs >= anchors_[-1][0]:
            return anchors_[-1][1]
        for (t1, d1), (t2, d2) in zip(anchors_, anchors_[1:]):
            if t1 <= time_secs <= t2:
                if t2 <= t1:
                    return d2
                frac = (time_secs - t1) / (t2 - t1)
                return int(round(d1 + (d2 - d1) * frac))
        return default_delay

    result: list[tuple[float, float]] = []
    for idx, stop in enumerate(trip.stops):
        a_delay = arr_delay[idx]
        if a_delay is None:
            a_delay = interpolate(arrival_anchors or anchors, stop.arr_secs)
        d_delay = dep_delay[idx]
        if d_delay is None:
            d_delay = interpolate(anchors or arrival_anchors, stop.dep_secs)
        result.append((stop.arr_secs + a_delay, stop.dep_secs + d_delay))
    return result


def is_trip_cancelled(
    rt_trip: RtTripUpdate | None, trip: TripRecord | None = None
) -> bool:
    """Return whether the realtime data marks the whole trip as cancelled.

    A trip-level cancellation/deletion always counts. If only stop updates
    are present, every reported stop must be skipped. With ``trip`` given,
    the updates must additionally cover *all* stops of the trip: feeds often
    report just the skipped stop for an otherwise running train, and that
    must not make the entire train disappear.
    """
    if rt_trip is None:
        return False
    if rt_trip.schedule_relationship in (TRIP_CANCELED, TRIP_DELETED):
        return True
    if not rt_trip.stop_updates:
        return False
    if not all(
        update.schedule_relationship in (STOP_SKIPPED, STOP_UNSCHEDULED)
        for update in rt_trip.stop_updates
    ):
        return False
    if trip is None:
        return True
    if not trip.stops:
        return False
    seq_to_index = {stop.seq: idx for idx, stop in enumerate(trip.stops)}
    stop_id_to_index: dict[str, int] = {}
    for idx, stop in enumerate(trip.stops):
        stop_id_to_index.setdefault(stop.stop_id, idx)
    covered: set[int] = set()
    for update in rt_trip.stop_updates:
        matched_idx: int | None = None
        if update.stop_sequence is not None:
            matched_idx = seq_to_index.get(update.stop_sequence)
        if matched_idx is None and update.stop_id:
            matched_idx = stop_id_to_index.get(update.stop_id)
        if matched_idx is not None:
            covered.add(matched_idx)
    return len(covered) == len(trip.stops)


def crossing_estimate(
    trip: TripRecord,
    rt_trip: RtTripUpdate | None,
    midnight_epoch: float,
) -> tuple[int, bool, bool, float]:
    """Compute the estimated crossing time for a trip.

    Returns ``(delay_seconds, cancelled, realtime, estimated_offset_secs)``
    where ``estimated_offset_secs`` is relative to the service-day midnight
    epoch.
    """
    cancelled = is_trip_cancelled(rt_trip, trip)
    if rt_trip is None:
        return 0, False, False, trip.pass_secs
    effective = effective_stop_times(trip, rt_trip, midnight_epoch)
    prev_idx = next(
        (idx for idx, stop in enumerate(trip.stops) if stop.seq == trip.prev_seq), None
    )
    next_idx = next(
        (idx for idx, stop in enumerate(trip.stops) if stop.seq == trip.next_seq), None
    )
    if prev_idx is None or next_idx is None:
        delay = int(rt_trip.trip_delay or 0)
        return delay, cancelled, True, trip.pass_secs + delay
    eff_prev_dep = effective[prev_idx][1]
    eff_next_arr = effective[next_idx][0]
    estimated = eff_prev_dep + trip.planned_offset * (eff_next_arr - eff_prev_dep)
    delay = int(round(estimated - trip.pass_secs))
    return delay, cancelled, True, estimated
