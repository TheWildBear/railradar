#!/usr/bin/env python3
"""Live probe for RailRadar without Home Assistant.

Downloads the public DELFI/gtfs.de timetable feeds into a cache directory,
builds a point index and prints the upcoming trains and their live map
positions. Intended for data checks and debugging; not needed at runtime.

    python scripts/live_probe.py --lat 48.1416 --lon 11.5360 --radius 150
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import sqlite3  # noqa: E402

from custom_components.railradar.const import (  # noqa: E402
    ALL_CATEGORY_GROUPS,
    GTFS_FEEDS,
    GTFS_REALTIME_URL,
)
from custom_components.railradar.gtfs_rt import parse_feed  # noqa: E402
from custom_components.railradar.gtfs_static import build_point_index  # noqa: E402
from custom_components.railradar.passages import compute_passages, compute_positions  # noqa: E402

USER_AGENT = "RailRadar-live-probe/0.1"


def _download(url: str, target: Path, max_age_days: float = 7.0) -> None:
    if target.exists() and time.time() - target.stat().st_mtime < max_age_days * 86400:
        return
    print(f"Downloading {url} -> {target}", flush=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=600) as resp:
        tmp = target.with_suffix(".part")
        with tmp.open("wb") as handle:
            while chunk := resp.read(1024 * 256):
                handle.write(chunk)
        tmp.replace(target)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lat", type=float, required=True)
    parser.add_argument("--lon", type=float, required=True)
    parser.add_argument("--radius", type=float, default=150.0)
    parser.add_argument("--horizon", type=int, default=120)
    parser.add_argument("--map-radius", type=float, default=20.0)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "railradar")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--no-realtime", action="store_true")
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args()

    feeds: dict[str, Path] = {}
    for feed, spec in GTFS_FEEDS.items():
        path = args.cache / spec["cache_name"]
        _download(spec["url"], path)
        feeds[feed] = path

    index_path = args.cache / f"probe_{args.lat:.4f}_{args.lon:.4f}_{int(args.radius)}.sqlite"
    if args.rebuild or not index_path.exists():
        started = time.monotonic()
        print("Building point index (this scans both Germany-wide timetable feeds)...", flush=True)
        meta = build_point_index(feeds, args.lat, args.lon, args.radius, index_path)
        print(
            f"Index ready in {time.monotonic() - started:.0f}s: {meta.trip_count} trips, "
            f"{meta.shape_count} shapes, feed {meta.feed_version}",
            flush=True,
        )

    rt_feed = None
    if not args.no_realtime:
        req = urllib.request.Request(
            GTFS_REALTIME_URL,
            headers={"User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = resp.read()
        rt_feed = parse_feed(payload)
        print(f"Realtime feed: {len(rt_feed.trips)} trip updates, timestamp {rt_feed.timestamp}")

    now = datetime.now(UTC)
    conn = sqlite3.connect(index_path)
    try:
        passages = compute_passages(conn, now, args.horizon, set(ALL_CATEGORY_GROUPS), rt_feed)
        positions = compute_positions(
            conn,
            passages,
            now,
            point_lat=args.lat,
            point_lon=args.lon,
            map_radius_km=args.map_radius,
            max_trains=50,
            rt_feed=rt_feed,
        )
    finally:
        conn.close()

    print(f"\nNext {min(args.limit, len(passages))} of {len(passages)} trains within {args.horizon} min:")
    for passage in passages[: args.limit]:
        local = passage.estimated.astimezone()
        delay = f"+{passage.delay_seconds}s" if passage.delay_seconds > 0 else f"{passage.delay_seconds}s"
        source = "RT" if passage.realtime else "Plan"
        print(
            f"  {local:%H:%M:%S}  {passage.line:<8} {delay:>6}  {source:<4}  "
            f"{passage.origin} -> {passage.destination}  [{passage.direction}]"
        )

    print(f"\n{len(positions)} trains on the map (radius {args.map_radius} km):")
    for position in positions[: args.limit]:
        p = position.passage
        print(
            f"  {p.line:<8} {position.latitude:.5f},{position.longitude:.5f}  "
            f"{position.status:<11} next {position.next_stop}  eta {p.estimated.astimezone():%H:%M:%S}"
        )

    print("\nJSON sample:")
    print(
        json.dumps(
            {
                "trains": [p.as_dict() for p in passages[: args.limit]],
                "map": [p.as_attributes() for p in positions[: min(3, len(positions))]],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
