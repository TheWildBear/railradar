"""Tests for feed downloads, metadata and index lifecycle."""

from __future__ import annotations

import os
import time
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.core import HomeAssistant

from custom_components.railradar.const import GTFS_FEEDS
from custom_components.railradar.feed_manager import FeedManager
from custom_components.railradar.gtfs_static import read_meta
from custom_components.railradar.models import IndexMeta


def _meta(path, *, age: float = 0, lat: float = 48.0, lon: float = 11.02, radius: float = 150.0) -> IndexMeta:
    return IndexMeta(
        built_at=time.time() - age,
        latitude=lat,
        longitude=lon,
        radius=radius,
        feed_version="test",
        feed_checked_at=time.time() - age,
        trip_count=5,
        shape_count=2,
    )


class _FakeContent:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def iter_chunked(self, size: int):
        for chunk in self._chunks:
            yield chunk


class _FakeResponse:
    def __init__(self, status: int = 200, chunks: list[bytes] | None = None, etag: str | None = '"etag-1"') -> None:
        self.status = status
        self.headers = {"ETag": etag} if etag else {}
        self.content = _FakeContent(chunks or [])

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientError(f"HTTP {self.status}")


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


async def test_meta_helpers(hass: HomeAssistant, tmp_path) -> None:
    """Static metadata is loaded, saved and zip freshness is checked."""
    manager = FeedManager(hass)
    manager.cache_dir = tmp_path / "cache"
    manager._meta_cache = None
    assert await manager._async_load_static_meta() == {}
    manager._meta_cache["rv"] = {"etag": "abc"}
    await manager._async_save_static_meta()
    again = FeedManager(hass)
    again.cache_dir = manager.cache_dir
    assert await again._async_load_static_meta() == {"rv": {"etag": "abc"}}

    # Corrupt JSON falls back to an empty dict.
    (manager.cache_dir / "static_meta.json").write_text("{broken", "utf-8")
    corrupt = FeedManager(hass)
    corrupt.cache_dir = manager.cache_dir
    assert await corrupt._async_load_static_meta() == {}

    zip_path = manager.cache_dir / "x.zip"
    assert not manager._zip_fresh(zip_path, 7)
    zip_path.write_bytes(b"x")
    assert manager._zip_fresh(zip_path, 7)
    old = time.time() - 8 * 86400
    os.utime(zip_path, (old, old))
    assert not manager._zip_fresh(zip_path, 7)


async def test_read_meta_missing_and_corrupt(hass: HomeAssistant, tmp_path) -> None:
    """Reading metadata handles missing and corrupt files."""
    manager = FeedManager(hass)
    manager.cache_dir = tmp_path
    assert await manager._async_read_meta(tmp_path / "missing.sqlite") is None
    broken = tmp_path / "broken.sqlite"
    broken.write_bytes(b"not a database")
    assert await manager._async_read_meta(broken) is None


async def test_ensure_index_uses_fresh_cache(hass: HomeAssistant, tmp_path) -> None:
    """A fresh, matching index is returned without downloads."""
    manager = FeedManager(hass)
    manager.cache_dir = tmp_path
    path = manager.index_path("fresh_entry")
    path.write_bytes(b"placeholder")
    with (
        patch.object(manager, "_async_read_meta", return_value=_meta(path)) as read_meta_mock,
        patch.object(manager, "_async_download_feed") as download_mock,
    ):
        result = await manager.async_ensure_index("fresh_entry", 48.0, 11.02, 150.0, 7)
    assert result == path
    assert read_meta_mock.await_count == 1
    download_mock.assert_not_awaited()


async def test_ensure_index_rebuilds_on_changed_point(hass: HomeAssistant, gtfs_zips, tmp_path) -> None:
    """A moved point rebuilds the index from the downloaded feeds."""
    manager = FeedManager(hass)
    manager.cache_dir = tmp_path
    path = manager.index_path("moved_entry")
    path.write_bytes(b"placeholder")

    async def fake_download(feed: str, refresh_days: int):
        return gtfs_zips[feed]

    with (
        patch.object(manager, "_async_read_meta", return_value=_meta(path, lat=49.0)),
        patch.object(manager, "_async_download_feed", fake_download),
    ):
        result = await manager.async_ensure_index("moved_entry", 48.0, 11.02, 150.0, 7)
    assert result == path
    import sqlite3

    conn = sqlite3.connect(path)
    try:
        meta = read_meta(conn)
    finally:
        conn.close()
    assert meta.latitude == 48.0
    assert meta.trip_count == 5


async def test_ensure_index_keeps_old_on_download_failure(hass: HomeAssistant, tmp_path) -> None:
    """A stale index stays in place when downloading fails."""
    manager = FeedManager(hass)
    manager.cache_dir = tmp_path
    path = manager.index_path("old_entry")
    path.write_bytes(b"old-index")

    async def failing_download(feed: str, refresh_days: int):
        raise aiohttp.ClientError("offline")

    with (
        patch.object(manager, "_async_read_meta", return_value=_meta(path, age=10 * 86400)),
        patch.object(manager, "_async_download_feed", failing_download),
        patch("custom_components.railradar.feed_manager._LOGGER.warning") as warn_mock,
    ):
        result = await manager.async_ensure_index("old_entry", 48.0, 11.02, 150.0, 7)
    assert result == path
    assert path.read_bytes() == b"old-index"
    warn_mock.assert_called_once()
    assert manager.last_index_error("old_entry") is not None
    assert "offline" in (manager.last_index_error("old_entry") or "")


async def test_ensure_index_raises_without_index_on_failure(hass: HomeAssistant, tmp_path) -> None:
    """Without an existing index a download failure is raised."""
    manager = FeedManager(hass)
    manager.cache_dir = tmp_path

    async def failing_download(feed: str, refresh_days: int):
        raise aiohttp.ClientError("offline")

    with (
        patch.object(manager, "_async_download_feed", failing_download),
        pytest.raises(aiohttp.ClientError),
    ):
        await manager.async_ensure_index("new_entry", 48.0, 11.02, 150.0, 7)


async def test_remove_index(hass: HomeAssistant, tmp_path) -> None:
    """Removing an entry deletes the database and sidecar files."""
    manager = FeedManager(hass)
    manager.cache_dir = tmp_path
    path = manager.index_path("gone_entry")
    for suffix in ("", "-wal", "-shm", "-journal", ".building"):
        legacy = type(path)(str(path) + suffix)
        legacy.write_bytes(b"x")
    await manager.async_remove_index("gone_entry")
    for suffix in ("", "-wal", "-shm", "-journal", ".building"):
        assert not type(path)(str(path) + suffix).exists()


async def test_download_feed_uses_etag_and_304(hass: HomeAssistant, tmp_path) -> None:
    """Feed downloads use ETag, stream to disk and accept 304."""
    manager = FeedManager(hass)
    manager.cache_dir = tmp_path
    manager._meta_cache = None
    spec = GTFS_FEEDS["rv"]
    path = tmp_path / spec["cache_name"]

    # First download: 200 with chunks and ETag.
    session = _FakeSession([_FakeResponse(200, [b"abc", b"def"], etag='"v1"')])
    with patch(
        "custom_components.railradar.feed_manager.async_get_clientsession",
        return_value=session,
    ):
        result = await manager._async_download_feed("rv", 7)
    assert result == path
    assert path.read_bytes() == b"abcdef"
    assert session.calls[0][0] == spec["url"]
    assert "If-None-Match" not in session.calls[0][1]["headers"]
    assert manager._meta_cache["rv"]["etag"] == '"v1"'
    assert manager._meta_cache["rv"]["size"] == 6

    # Fresh file: no HTTP call at all.
    session = _FakeSession([])
    with patch(
        "custom_components.railradar.feed_manager.async_get_clientsession",
        return_value=session,
    ):
        result = await manager._async_download_feed("rv", 7)
    assert result == path
    assert session.calls == []

    # Old file: conditional request gets 304 and keeps the file.
    old = time.time() - 10 * 86400
    os.utime(path, (old, old))
    session = _FakeSession([_FakeResponse(304, [], etag=None)])
    with patch(
        "custom_components.railradar.feed_manager.async_get_clientsession",
        return_value=session,
    ):
        result = await manager._async_download_feed("rv", 7)
    assert result == path
    assert path.read_bytes() == b"abcdef"
    assert session.calls[0][1]["headers"]["If-None-Match"] == '"v1"'
    assert time.time() - path.stat().st_mtime < 60

    # Empty body with 200 is rejected.
    os.utime(path, (old, old))
    session = _FakeSession([_FakeResponse(200, [], etag='"v2"')])
    with (
        patch(
            "custom_components.railradar.feed_manager.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(OSError),
    ):
        await manager._async_download_feed("rv", 7)
    # Old file is still intact.
    assert path.read_bytes() == b"abcdef"

    # HTTP error is raised.
    os.utime(path, (old, old))
    session = _FakeSession([_FakeResponse(503, [], etag=None)])
    with (
        patch(
            "custom_components.railradar.feed_manager.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(aiohttp.ClientError),
    ):
        await manager._async_download_feed("rv", 7)


def _station_xml() -> bytes:
    xml = (
        '<?xml version="1.0"?><PublicationDelivery xmlns="http://www.netex.org.uk/netex">'
        '<dataObjects><CompositeFrame><frames><SiteFrame><stopPlaces>'
        '<StopPlace id="dhid:de:09162:7:EdB"><keyList>'
        '<KeyValue><Key>EVA</Key><Value>8004129</Value></KeyValue></keyList>'
        '<Name lang="de">München-Hackerbrücke</Name><quays><Quay><Name>Gleis 1</Name></Quay></quays></StopPlace>'
        '<StopPlace id="dhid:de:09162:8:EdB"><keyList>'
        '<KeyValue><Key>EVA</Key><Value>8004128</Value></KeyValue></keyList>'
        '<Name lang="de">München Donnersbergerbrücke</Name></StopPlace>'
        '</stopPlaces></SiteFrame></frames></CompositeFrame></dataObjects></PublicationDelivery>'
    )
    return xml.encode("utf-8")


async def test_station_directory_cached_and_downloaded(hass: HomeAssistant, tmp_path) -> None:
    """A fresh station directory is cached; a missing one is downloaded and parsed."""
    import gzip
    import json

    from custom_components.railradar.openstation import StationDirectory

    manager = FeedManager(hass)
    manager.cache_dir = tmp_path
    fresh = StationDirectory([("München Hbf", "8000261")])
    with patch.object(manager, "_async_read_station_directory", return_value=(fresh, time.time())):
        result = await manager.async_ensure_station_directory()
    assert result.resolve("München Hbf") == "8000261"

    # Missing cache: download gzip NeTEx, parse and persist compact JSON.
    manager2 = FeedManager(hass)
    manager2.cache_dir = tmp_path
    session = _FakeSession([_FakeResponse(200, [gzip.compress(_station_xml())], etag=None)])
    with patch(
        "custom_components.railradar.feed_manager.async_get_clientsession",
        return_value=session,
    ):
        result2 = await manager2.async_ensure_station_directory()
    assert len(result2) == 2
    assert result2.resolve("München Hackerbrücke") == "8004129"
    saved = json.loads(manager2.station_map_path.read_text("utf-8"))
    assert saved["version"] == 1
    assert ["München-Hackerbrücke", "8004129"] in saved["stations"]
    assert len(saved["stations"]) == 2
    assert not (tmp_path / "openstation_netex.tmp").exists()
    # The GET must not let aiohttp transparently decompress the gzip payload.
    assert session.calls[0][1]["auto_decompress"] is False
    assert session.calls[0][0] == "https://bahnhof.de/daten/netex"

    # Fresh compact cache is used on a new manager without any HTTP call.
    session2 = _FakeSession([])
    manager3 = FeedManager(hass)
    manager3.cache_dir = tmp_path
    with patch(
        "custom_components.railradar.feed_manager.async_get_clientsession",
        return_value=session2,
    ):
        result3 = await manager3.async_ensure_station_directory()
    assert result3.resolve("München Hackerbrücke") == "8004129"
    assert session2.calls == []


async def test_station_directory_keeps_old_on_failure(hass: HomeAssistant, tmp_path) -> None:
    """A failed refresh keeps the old station directory; no cache raises."""
    import json

    manager = FeedManager(hass)
    manager.cache_dir = tmp_path
    old = {
        "version": 1,
        "updated_at": time.time() - 40 * 86400,
        "stations": [["München Hbf", "8000261"]],
    }
    manager.station_map_path.write_text(json.dumps(old), "utf-8")

    async def broken_get(url, **kwargs):
        raise aiohttp.ClientError("offline")

    class BrokenSession:
        def get(self, url, **kwargs):
            raise aiohttp.ClientError("offline")

    with (
        patch(
            "custom_components.railradar.feed_manager.async_get_clientsession",
            return_value=BrokenSession(),
        ),
        patch("custom_components.railradar.feed_manager._LOGGER.warning") as warn_mock,
    ):
        result = await manager.async_ensure_station_directory()
    assert result.resolve("München Hbf") == "8000261"
    warn_mock.assert_called_once()

    # Corrupt JSON without an old fallback propagates an error.
    corrupt = FeedManager(hass)
    corrupt.cache_dir = tmp_path / "corrupt"
    corrupt.cache_dir.mkdir()
    (corrupt.cache_dir / "openstation_stations.json").write_text("{broken", "utf-8")
    with (
        patch(
            "custom_components.railradar.feed_manager.async_get_clientsession",
            return_value=BrokenSession(),
        ),
        pytest.raises(aiohttp.ClientError),
    ):
        await corrupt.async_ensure_station_directory()
