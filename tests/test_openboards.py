"""Tests for DB OpenBoards planning, matching, client and station directory."""

from __future__ import annotations

import gzip
import sqlite3
from datetime import UTC, datetime

import pytest

from custom_components.railradar.openboards import (
    KIND_DEPARTURES,
    OpenBoardsAuthError,
    OpenBoardsClient,
    OpenBoardsError,
    build_feed_from_boards,
    normalize_line,
    plan_openboards_queries,
)
from custom_components.railradar.openstation import (
    StationDirectory,
    normalize_station_name,
    parse_openstation_netex,
    station_name_variants,
)
from custom_components.railradar.passages import compute_passages

UTC = UTC
NOW = datetime(2026, 12, 27, 7, 10, tzinfo=UTC)


def _epoch(day: int, hour: int, minute: int, second: int = 0) -> float:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=UTC).timestamp()


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat().replace("+00:00", "Z")


def _directory() -> StationDirectory:
    return StationDirectory(
        [
            ("Alpha", "8000001"),
            ("Beta", "8000002"),
            ("Gamma", "8000003"),
            ("Delta", "8000004"),
            ("München Hbf", "8000261"),
        ]
    )


def _netex(stations: list[tuple[str, str]], *, nested_eva: str = "9999999") -> str:
    blocks = []
    for name, eva in stations:
        blocks.append(
            f"""
            <StopPlace id="dhid:de:00000:{eva}:EdB">
              <keyList>
                <KeyValue><Key>NORMALIZED_ID_URI</Key><Value>https://id.vdv.de/dhid/{eva}</Value></KeyValue>
                <KeyValue><Key>EVA</Key><Value>{eva}</Value></KeyValue>
              </keyList>
              <Name lang="de">{name}<Text lang="de">{name}</Text></Name>
              <quays>
                <Quay id="q-{eva}">
                  <keyList><KeyValue><Key>EVA</Key><Value>{nested_eva}</Value></KeyValue></keyList>
                  <Name lang="de">Gleis 1</Name>
                </Quay>
              </quays>
            </StopPlace>"""
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<PublicationDelivery xmlns="http://www.netex.org.uk/netex"><dataObjects>'
        "<CompositeFrame><frames><SiteFrame><stopPlaces>"
        + "".join(blocks)
        + "</stopPlaces></SiteFrame></frames></CompositeFrame></dataObjects></PublicationDelivery>"
    )


def test_station_names_and_directory() -> None:
    """Station names are normalized and resolved unambiguously."""
    assert normalize_line("S 1") == "S1"
    assert normalize_line("RE 1") == "RE1"
    assert normalize_station_name("München-Hackerbrücke") == "munchen hackerbrucke"
    assert station_name_variants("München Hbf Gl.27-36")[0] == "munchen hbf"
    assert station_name_variants("Neustadt (Weinstr) Hbf")[0] == "neustadt (weinstr) hbf"

    directory = _directory()
    assert len(directory) == 5
    assert directory.resolve("München-Hackerbrücke") is None
    assert directory.resolve("München Hbf Gl.27-36") == "8000261"
    assert directory.resolve("Beta") == "8000002"
    assert directory.resolve("Unbekannt") is None
    restored = StationDirectory.from_json(directory.to_json())
    assert restored.resolve("Gamma") == "8000003"

    # Parentheses are kept in the primary key; the base key helps when GTFS
    # omits or adds a qualifier, but ambiguous base names are not resolved.
    qualified = StationDirectory(
        [("Neustadt (Weinstr) Hbf", "8001"), ("Neustadt (Hessen)", "8002"), ("Neustadt", "8003")]
    )
    assert qualified.resolve("Neustadt (Weinstr) Hbf") == "8001"
    ambiguous = StationDirectory([("Neustadt (Weinstr) Hbf", "8001"), ("Neustadt (Hessen) Hbf", "8002")])
    assert ambiguous.resolve("Neustadt Hbf") is None


def test_parse_openstation_plain_and_gzip(tmp_path) -> None:
    """The NeTEx parser extracts station EVA numbers and ignores quay EVA numbers."""
    stations = [("München-Hackerbrücke", "8004129"), ("Arnstadt Hbf", "8010007"), ("Bad & Name", "8000005")]
    xml = _netex(stations).replace("Bad & Name", "Bad &amp; Name")
    plain = tmp_path / "netex.xml"
    plain.write_text(xml, encoding="utf-8")
    assert parse_openstation_netex(plain) == sorted(stations, key=lambda x: x[0])

    gz = tmp_path / "netex.gz"
    with gzip.open(gz, "wb") as handle:
        handle.write(xml.encode("utf-8"))
    assert parse_openstation_netex(gz) == sorted(stations, key=lambda x: x[0])

    # Non-EVA / malformed entries are skipped.
    bad = tmp_path / "bad.xml"
    bad.write_text(
        _netex([("NoEva", "12345")]).replace("<Value>NoEva</Value>", ""),
        encoding="utf-8",
    )
    assert parse_openstation_netex(bad) == []


def test_plan_queries(index_path) -> None:
    """Anchor stations and board expectations are planned for upcoming trips."""
    plan = plan_openboards_queries(
        index_path, NOW, 180, {"regional", "sbahn", "long_distance"}, _directory()
    )
    assert set(plan.stations) == {"8000001", "8000002", "8000003", "8000004"}
    assert len(plan.stations["8000002"].departures) == 3  # RE1 twice + S1
    assert all(not s.arrivals for s in plan.stations.values() if s.eva == "8000002")
    assert len(plan.stations["8000003"].arrivals) == 3
    assert all(not s.departures for s in plan.stations.values() if s.eva == "8000003")
    assert len(plan.stations["8000001"].departures) == 1  # ICE
    assert len(plan.stations["8000004"].arrivals) == 1
    assert plan.request_count == 4
    assert plan.trip_anchors["rv:T_RE"] == (1, 2)
    assert plan.trip_ids["rv:T_RE"] == "T_RE"
    assert plan.trip_anchors["fv:T_ICE"] == (0, 1)

    beta = plan.stations["8000002"].departures[0]
    assert beta.kind == KIND_DEPARTURES
    assert beta.line == "RE1"
    assert beta.planned_epoch == _epoch(27, 7, 9)  # 08:09 local

    # Horizon and category filters are honoured.
    short = plan_openboards_queries(index_path, NOW, 10, {"regional"}, _directory())
    assert all(e.line.startswith(("RE", "RB")) or e.line in {"RE1", "RE2"} for s in short.stations.values() for e in (*s.departures, *s.arrivals))

    # Unknown station names are skipped, and station count is capped.
    empty_dir = StationDirectory([])
    empty = plan_openboards_queries(index_path, NOW, 180, {"regional"}, empty_dir)
    assert not empty.stations and empty.skipped_stops > 0
    capped = plan_openboards_queries(
        index_path, NOW, 180, {"regional", "sbahn", "long_distance"}, _directory(), max_stations=2
    )
    assert len(capped.stations) == 2
    assert all(key in {"8000002", "8000003"} for key in capped.stations)
    assert set(capped.trip_anchors) <= {"rv:T_RE", "rv:T_S", "rv:T_EXTRA"}


def _boards() -> dict[str, tuple[list[dict] | None, list[dict] | None]]:
    def entry(line: str, planned: float, actual: float, *, cancelled: bool = False) -> dict:
        return {
            "timeSchedule": _iso(planned),
            "time": _iso(actual),
            "cancelled": cancelled,
            "transport": {"line": {"name": line}, "category": line.split()[0] if " " in line else line[:2], "journeyNumber": 1},
        }

    return {
        "8000002": (
            [
                entry("RE 1", _epoch(27, 7, 9), _epoch(27, 7, 10, 20)),  # +80 s
                entry("S 1", _epoch(27, 8, 9), _epoch(27, 8, 9), cancelled=True),
                entry("RB9", _epoch(27, 7, 9), _epoch(27, 7, 30)),  # wrong line
                entry("RE1", _epoch(27, 11, 0), _epoch(27, 11, 0)),  # outside window
            ],
            None,
        ),
        "8000003": (
            None,
            [
                entry("RE1", _epoch(27, 7, 20), _epoch(27, 7, 22)),  # +120 s
                entry("S1", _epoch(27, 8, 20), _epoch(27, 8, 20), cancelled=True),
            ],
        ),
        "8000001": (
            [entry("ICE 99", _epoch(27, 9, 0), _epoch(27, 9, 1))],
            None,
        ),
        "8000004": (
            None,
            [entry("ICE 99", _epoch(27, 9, 20), _epoch(27, 9, 21))],
        ),
    }


def test_build_feed_matches_and_interpolates(index_path) -> None:
    """Board entries are matched to GTFS trips and produce the same RtFeed model."""
    plan = plan_openboards_queries(
        index_path, NOW, 180, {"regional", "sbahn", "long_distance"}, _directory()
    )
    feed = build_feed_from_boards(NOW, plan, _boards())
    assert feed.timestamp == int(NOW.timestamp())
    # The synthetic EXTRA trip duplicates the RE1 schedule, so it matches the
    # same board entry as T_RE; both receive the same delay.
    assert set(feed.trips) == {"T_RE", "T_EXTRA", "T_S", "T_ICE"}
    re_updates = {u.stop_sequence: u for u in feed.trips["T_RE"].stop_updates}
    assert re_updates[1].departure_delay == 80
    assert re_updates[2].arrival_delay == 120
    assert feed.trips["T_S"].schedule_relationship == 3
    assert all(u.schedule_relationship == 1 for u in feed.trips["T_S"].stop_updates)
    ice_updates = {u.stop_sequence: u for u in feed.trips["T_ICE"].stop_updates}
    assert ice_updates[0].departure_delay == 60
    assert ice_updates[1].arrival_delay == 60

    conn = sqlite3.connect(index_path)
    try:
        passages = compute_passages(
            conn, NOW, 180, {"regional", "sbahn", "long_distance"}, feed
        )
    finally:
        conn.close()
    by_key = {p.trip_key: p for p in passages}
    assert set(by_key) == {"rv:T_EXTRA", "rv:T_RE", "fv:T_ICE"}
    assert by_key["rv:T_RE"].delay_seconds == 100
    assert by_key["rv:T_RE"].realtime is True
    assert by_key["rv:T_RE"].data_source == "openboards"
    assert by_key["fv:T_ICE"].delay_seconds == 60
    assert by_key["rv:T_EXTRA"].delay_seconds == 100
    assert by_key["rv:T_EXTRA"].realtime is True


def test_build_feed_does_not_overreact_to_single_cancellation(index_path) -> None:
    """One cancelled board entry does not mark the whole trip as cancelled."""
    plan = plan_openboards_queries(index_path, NOW, 180, {"regional", "sbahn", "long_distance"}, _directory())
    boards = _boards()
    # Remove the Gamma arrival board; only the cancelled Beta departure for S1
    # plus the normal RE1 departure remain.
    boards["8000003"] = (None, None)
    feed = build_feed_from_boards(NOW, plan, boards)
    assert "T_RE" in feed.trips
    assert "T_S" in feed.trips
    s_updates = {u.stop_sequence: u for u in feed.trips["T_S"].stop_updates}
    # S1 is not cancelled as a whole; a neutral update for Gamma was added.
    assert feed.trips["T_S"].schedule_relationship == 0
    assert {u.schedule_relationship for u in s_updates.values()} == {0}
    assert 1 in s_updates and 2 in s_updates


class _Resp:
    def __init__(self, status: int, payload: object = None) -> None:
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, content_type=None):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _Session:
    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[dict] = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        result = self.handler(url, kwargs)
        if isinstance(result, Exception):
            raise result
        return result


async def test_openboards_client_success_and_payload(index_path) -> None:
    """The client posts board requests with credentials and parses responses."""
    plan = plan_openboards_queries(index_path, NOW, 180, {"regional"}, _directory())

    def handler(url, kwargs):
        endpoint = url.rsplit("/", 1)[-1]
        eva = kwargs["json"]["stopPlaceOrStation"]["evaNumbers"][0]
        return _Resp(200, {endpoint: [{"eva": eva, "endpoint": endpoint}]})

    session = _Session(handler)
    client = OpenBoardsClient(session, "api-key", "client-id")
    boards = await client.async_fetch_boards(
        plan, NOW, NOW, max_concurrency=2
    )
    assert set(boards) == set(plan.stations)
    sent = session.calls[0]
    assert sent["url"].startswith("https://apis.deutschebahn.com/db-api-marketplace/apis/open-boards/v1/")
    assert sent["headers"]["DB-Api-Key"] == "api-key"
    assert sent["headers"]["DB-Client-Id"] == "client-id"
    payload = sent["json"]
    assert payload["timeWindow"]["timeStart"].endswith("Z")
    assert payload["maxViaStops"] == 0
    assert payload["maxEntriesPerTransportType"] == 50
    assert len(session.calls) == plan.request_count


async def test_openboards_client_errors(index_path) -> None:
    """Auth errors, rate limits, HTTP errors and partial failures are handled."""
    plan = plan_openboards_queries(index_path, NOW, 180, {"regional", "sbahn", "long_distance"}, _directory())

    for status, exc_type in ((401, OpenBoardsAuthError), (403, OpenBoardsAuthError), (429, OpenBoardsError), (500, OpenBoardsError)):
        session = _Session(lambda url, kwargs, status=status: _Resp(status))
        client = OpenBoardsClient(session, "k", "c")
        with pytest.raises(exc_type):
            await client.async_fetch_boards(plan, NOW, NOW)

    # One failing station is skipped; the others are returned.
    def partial(url, kwargs):
        eva = kwargs["json"]["stopPlaceOrStation"]["evaNumbers"][0]
        if eva == "8000002":
            return _Resp(500)
        return _Resp(200, {url.rsplit("/", 1)[-1]: [{"eva": eva}]})

    session = _Session(partial)
    client = OpenBoardsClient(session, "k", "c")
    boards = await client.async_fetch_boards(plan, NOW, NOW)
    assert "8000002" not in boards
    assert "8000003" in boards and "8000001" in boards

    # Auth failures are not swallowed by partial failure handling.
    def auth_one(url, kwargs):
        eva = kwargs["json"]["stopPlaceOrStation"]["evaNumbers"][0]
        return _Resp(401) if eva == "8000001" else _Resp(200, {"departures": []})

    with pytest.raises(OpenBoardsAuthError):
        await OpenBoardsClient(_Session(auth_one), "k", "c").async_fetch_boards(plan, NOW, NOW)

    # Network errors and malformed payloads become OpenBoardsError.
    with pytest.raises(OpenBoardsError):
        await OpenBoardsClient(_Session(lambda url, kwargs: __import__("aiohttp").ClientError("offline")), "k", "c").async_fetch_boards(plan, NOW, NOW)
    client = OpenBoardsClient(_Session(lambda url, kwargs: _Resp(200, ["not-a-dict"])), "k", "c")
    with pytest.raises(OpenBoardsError):
        await client._async_request("departures", {})
    # Missing endpoint list returns an empty list.
    assert await OpenBoardsClient(_Session(lambda url, kwargs: _Resp(200, {})), "k", "c")._async_request("arrivals", {}) == []
    # Non-dict entries are filtered out.
    data = await OpenBoardsClient(_Session(lambda url, kwargs: _Resp(200, {"departures": [{"a": 1}, "bad"]})), "k", "c")._async_request("departures", {})
    assert data == [{"a": 1}]


def test_merge_feeds_hybrid_semantics(index_path, rt_feed) -> None:
    """OpenBoards overlays matched trips; GTFS-RT remains base and gap filler."""
    from custom_components.railradar.gtfs_rt import is_trip_cancelled
    from custom_components.railradar.models import RtFeed, RtStopUpdate, RtTripUpdate
    from custom_components.railradar.openboards import merge_feeds

    plan = plan_openboards_queries(
        index_path, NOW, 180, {"regional", "sbahn", "long_distance"}, _directory()
    )
    ob_feed = build_feed_from_boards(NOW, plan, _boards())

    running = RtTripUpdate("T_CANCEL", None, None, None, 0, None, None, (RtStopUpdate(0, None, 60, 60, None, None, 0),))
    neutral = RtTripUpdate(
        "T_NEUTRAL",
        None,
        None,
        None,
        0,
        None,
        None,
        (
            RtStopUpdate(1, None, None, None, None, None, 1),
            RtStopUpdate(2, None, None, None, None, None, 0),
        ),
    )
    ob_trips = dict(ob_feed.trips)
    ob_trips["T_CANCEL"] = running
    ob_trips["T_NEUTRAL"] = neutral
    ob_extended = RtFeed(ob_feed.timestamp, ob_trips, ob_feed.entity_count, dict(ob_feed.sources))

    cancelled = RtTripUpdate("T_CANCEL", None, None, None, 3, None, None, ())
    gap = RtTripUpdate("T_GAP", None, None, None, 0, None, None, (RtStopUpdate(0, None, 0, 0, None, None, 0),))
    neutral_gtfs = RtTripUpdate(
        "T_NEUTRAL",
        None,
        None,
        None,
        0,
        None,
        None,
        (RtStopUpdate(2, None, None, 300, None, None, 0),),
    )
    gtfs = RtFeed(
        timestamp=int(NOW.timestamp()),
        trips={
            "T_CANCEL": cancelled,
            "T_GAP": gap,
            "T_NEUTRAL": neutral_gtfs,
            "T_RE": rt_feed.trips["T_RE"],
        },
        entity_count=6,
        sources={"T_GAP": "gtfs-rt"},
    )
    merged = merge_feeds(NOW, ob_extended, gtfs)
    assert merged is not None
    # GTFS-only trip remains and is labelled gtfs-rt.
    assert merged.trips["T_GAP"].stop_updates[0].arrival_delay == 0
    assert merged.sources["T_GAP"] == "gtfs-rt"
    # A GTFS-RT cancelled trip stays cancelled even if OpenBoards shows it running.
    assert merged.trips["T_CANCEL"].schedule_relationship == 3
    assert merged.sources["T_CANCEL"] == "gtfs-rt+openboards"
    # RE1 is covered by both sources.
    assert merged.sources["T_RE"] == "gtfs-rt+openboards"
    assert {u.stop_sequence for u in merged.trips["T_RE"].stop_updates} == {1, 2}
    # A neutral OpenBoards helper does not erase a real GTFS-RT delay.
    neutral_updates = {u.stop_sequence: u for u in merged.trips["T_NEUTRAL"].stop_updates}
    assert neutral_updates[1].schedule_relationship == 1
    assert neutral_updates[2].departure_delay == 300
    assert not is_trip_cancelled(merged.trips["T_NEUTRAL"])
    # OpenBoards-only and GTFS-only edge cases.
    assert merge_feeds(NOW, None, gtfs) is gtfs
    assert merge_feeds(NOW, ob_feed, None) is ob_feed
    assert merged.timestamp == int(NOW.timestamp())
    naive = datetime(2026, 12, 27, 7, 10)
    merged_naive = merge_feeds(naive, ob_extended, gtfs)
    assert merged_naive is not None and merged_naive.timestamp == int(naive.replace(tzinfo=UTC).timestamp())


def test_openboards_helper_edge_cases(index_path, rt_feed) -> None:
    """Parsing helpers, empty plans and merge extras behave defensively."""
    from custom_components.railradar.models import RtFeed, RtStopUpdate, RtTripUpdate
    from custom_components.railradar.openboards import (
        OpenBoardsPlan,
        _board_line,
        _parse_iso,
        merge_feeds,
    )

    assert _parse_iso(None) is None
    assert _parse_iso("") is None
    assert _parse_iso("not-a-date") is None
    assert _parse_iso("2026-12-27T08:00:00") is not None  # naive → Berlin
    assert _board_line({"transport": {"journeyDescription": "RE 1"}}) == "RE 1"
    assert _board_line({}) == ""

    naive = datetime(2026, 12, 27, 7, 10)
    plan = plan_openboards_queries(index_path, naive, 180, {"regional"}, _directory())
    assert plan.stations
    feed = build_feed_from_boards(naive, plan, _boards())
    assert feed.timestamp == int(naive.replace(tzinfo=UTC).timestamp())

    # Entries without usable timestamps are ignored.
    boards = _boards()
    boards["8000002"][0].append({"transport": {"line": {"name": "RE1"}}})
    feed2 = build_feed_from_boards(NOW, plan, boards)
    assert "T_RE" in feed2.trips

    # A missing trip-anchor mapping skips only that trip.
    broken_plan = OpenBoardsPlan(
        stations=plan.stations,
        trip_anchors={k: v for k, v in plan.trip_anchors.items() if k != "rv:T_RE"},
        trip_ids=plan.trip_ids,
    )
    broken_feed = build_feed_from_boards(NOW, broken_plan, _boards())
    assert "T_RE" not in broken_feed.trips

    # Extras without stop_sequence and an OpenBoards-only cancellation.
    ob_cancel = RtTripUpdate(
        "T_OBCANCEL", None, None, None, 3, None, None,
        (RtStopUpdate(None, None, None, None, None, None, 1),),
    )
    ob_extra = RtTripUpdate(
        "T_OBCANCEL2", None, None, None, 0, None, None,
        (RtStopUpdate(None, None, 30, 30, None, None, 0),),
    )
    running_gtfs = RtTripUpdate(
        "T_OBCANCEL", None, None, None, 0, None, None,
        (RtStopUpdate(0, None, 0, 0, None, None, 0), RtStopUpdate(None, None, 5, 5, None, None, 0)),
    )
    gtfs = RtFeed(int(NOW.timestamp()), {"T_OBCANCEL": running_gtfs}, 2)
    ob = RtFeed(int(NOW.timestamp()), {"T_OBCANCEL": ob_cancel, "T_OBCANCEL2": ob_extra}, 2, {"T_OBCANCEL": "openboards", "T_OBCANCEL2": "openboards"})
    merged = merge_feeds(NOW, ob, gtfs)
    assert merged is not None
    assert merged.trips["T_OBCANCEL"].schedule_relationship == 3
    assert merged.trips["T_OBCANCEL"].stop_updates[0].stop_sequence is None
    assert merged.trips["T_OBCANCEL2"].stop_updates[0].arrival_delay == 30
    assert merged.sources["T_OBCANCEL2"] == "openboards"
