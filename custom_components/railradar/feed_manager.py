"""Download and manage static GTFS feeds, the OpenStation directory and indexes.

Cache layout below ``config/railradar``
---------------------------------------
``fv_shapes.zip`` / ``rv_shapes.zip``
    Germany-wide DELFI/gtfs.de timetable archives (with shapes.txt).
``index_<entry_id>.sqlite``
    Compact corridor index for one configured point (built in a temporary
    file and atomically swapped in).
``static_meta.json``
    ETag and download metadata for the two timetable archives.
``openstation_stations.json``
    Compact OpenStation name → EVA directory used by the OpenBoards mode.

Concurrency and failure guarantees
----------------------------------
* One global lock serialises downloads/index builds, so two points never parse
  the large feeds at the same time.
* A per-entry lock avoids duplicate work for the same point.
* Downloads write to ``.part`` files and replace atomically.
* If a refresh fails, an existing index or station directory is kept; partial
  feed sets can never replace a working index.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CACHE_DIRNAME,
    GTFS_FEEDS,
    OPENSTATION_NETEX_URL,
    STATIC_META_NAME,
    STATION_MAP_MAX_AGE_DAYS,
    VERSION,
)
from .gtfs_static import build_point_index, read_meta
from .openstation import StationDirectory, parse_openstation_netex

_LOGGER = logging.getLogger(__name__)

USER_AGENT = f"RailRadar/{VERSION} (Home Assistant custom integration)"
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=900, sock_read=120)
META_SAVE_INTERVAL = 3600.0
STREAM_FLUSH_BYTES = 4 * 1024 * 1024


def _write_chunk(path: Path, data: bytes, first: bool) -> None:
    """Append one downloaded chunk (runs in an executor thread)."""
    mode = "wb" if first else "ab"
    with path.open(mode) as handle:
        handle.write(data)


class FeedManager:
    """Shared cache for static feed ZIPs and point indexes.

    All blocking work (file I/O, ZIP parsing, SQLite) runs in executor threads.
    Only one static download/build runs at a time to keep memory use bounded.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise the manager for one Home Assistant instance."""
        self.hass = hass
        self.cache_dir = Path(hass.config.path(CACHE_DIRNAME))
        self._feed_lock = asyncio.Lock()
        self._index_locks: dict[str, asyncio.Lock] = {}
        self._meta_cache: dict[str, Any] | None = None
        self._index_errors: dict[str, str] = {}
        self._station_lock = asyncio.Lock()
        self._station_cache: StationDirectory | None = None
        self._station_checked_at = 0.0

    def index_path(self, entry_id: str) -> Path:
        """Return the index database path for a config entry."""
        return self.cache_dir / f"index_{entry_id}.sqlite"

    def last_index_error(self, entry_id: str) -> str | None:
        """Return why the last index refresh fell back to an existing index."""
        return self._index_errors.get(entry_id)

    async def _async_stream_response(
        self, resp: aiohttp.ClientResponse, path: Path, label: str
    ) -> None:
        """Stream a response body to disk in larger chunks.

        Chunks are batched in memory up to ``STREAM_FLUSH_BYTES`` so the
        executor opens and closes the file far fewer times than for every
        network chunk.
        """
        buffer = bytearray()
        first = True
        async for chunk in resp.content.iter_chunked(256 * 1024):
            buffer.extend(chunk)
            if len(buffer) >= STREAM_FLUSH_BYTES:
                await self.hass.async_add_executor_job(
                    _write_chunk, path, bytes(buffer), first
                )
                first = False
                buffer.clear()
        if buffer:
            await self.hass.async_add_executor_job(
                _write_chunk, path, bytes(buffer), first
            )
            first = False
        if first:
            raise OSError(f"{label} download returned an empty body")

    def _lock_for(self, entry_id: str) -> asyncio.Lock:
        return self._index_locks.setdefault(entry_id, asyncio.Lock())

    async def _async_ensure_dirs(self) -> None:
        await self.hass.async_add_executor_job(
            lambda: self.cache_dir.mkdir(parents=True, exist_ok=True)
        )

    async def _async_read_meta(self, path: Path) -> Any | None:
        def _read() -> Any | None:
            if not path.exists():
                return None
            try:
                conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
                try:
                    return read_meta(conn)
                finally:
                    conn.close()
            except (sqlite3.Error, OSError, ValueError):
                _LOGGER.warning("Could not read RailRadar index metadata from %s", path)
                return None

        return await self.hass.async_add_executor_job(_read)

    async def _async_load_static_meta(self) -> dict[str, Any]:
        if self._meta_cache is not None:
            return self._meta_cache

        def _load() -> dict[str, Any]:
            try:
                loaded = json.loads((self.cache_dir / STATIC_META_NAME).read_text("utf-8"))
            except (OSError, ValueError):
                return {}
            return loaded if isinstance(loaded, dict) else {}

        self._meta_cache = await self.hass.async_add_executor_job(_load)
        return self._meta_cache

    async def _async_save_static_meta(self) -> None:
        meta = self._meta_cache or {}

        def _save() -> None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_dir / f"{STATIC_META_NAME}.tmp"
            tmp.write_text(json.dumps(meta, indent=2), "utf-8")
            os.replace(tmp, self.cache_dir / STATIC_META_NAME)

        await self.hass.async_add_executor_job(_save)

    def _zip_fresh(self, path: Path, refresh_days: int) -> bool:
        if not path.exists():
            return False
        try:
            age = time.time() - path.stat().st_mtime
        except OSError:
            return False
        return age <= refresh_days * 86400

    async def _async_download_feed(self, feed: str, refresh_days: int) -> Path:
        """Ensure a feed ZIP exists and is fresh; use ETag when refreshing."""
        spec = GTFS_FEEDS[feed]
        path = self.cache_dir / spec["cache_name"]
        if await self.hass.async_add_executor_job(self._zip_fresh, path, refresh_days):
            return path
        meta = await self._async_load_static_meta()
        feed_meta: dict[str, Any] = meta.setdefault(feed, {})
        headers = {"User-Agent": USER_AGENT}
        etag = feed_meta.get("etag")
        if etag and path.exists():
            headers["If-None-Match"] = etag
        session = async_get_clientsession(self.hass)
        async with session.get(spec["url"], headers=headers, timeout=DOWNLOAD_TIMEOUT) as resp:
            if resp.status == 304 and path.exists():
                await self.hass.async_add_executor_job(os.utime, path, None)
                feed_meta["checked_at"] = time.time()
                return path
            resp.raise_for_status()
            tmp = path.with_suffix(".part")
            await self._async_ensure_dirs()
            await self._async_stream_response(resp, tmp, "Static feed")
            await self.hass.async_add_executor_job(os.replace, tmp, path)
            new_etag = resp.headers.get("ETag")
            if new_etag:
                feed_meta["etag"] = new_etag
            feed_meta["checked_at"] = time.time()
            feed_meta["size"] = path.stat().st_size if path.exists() else 0
            await self._async_save_static_meta()
            _LOGGER.info("Downloaded RailRadar static feed %s (%s)", feed, spec["name"])
            return path

    async def async_ensure_index(
        self,
        entry_id: str,
        latitude: float,
        longitude: float,
        radius: float,
        refresh_days: int,
        *,
        force: bool = False,
    ) -> Path | None:
        """Make sure a fresh point index exists; return its path or ``None``."""
        path = self.index_path(entry_id)
        async with self._lock_for(entry_id):
            meta = await self._async_read_meta(path)
            if (
                not force
                and meta is not None
                and meta.trip_count >= 0
                and time.time() - meta.built_at <= refresh_days * 86400
                and abs(meta.latitude - latitude) < 1e-7
                and abs(meta.longitude - longitude) < 1e-7
                and abs(meta.radius - radius) < 0.01
            ):
                self._index_errors.pop(entry_id, None)
                return path
            async with self._feed_lock:
                # Another entry may have just rebuilt this index while we waited.
                meta = await self._async_read_meta(path)
                if (
                    not force
                    and meta is not None
                    and time.time() - meta.built_at <= refresh_days * 86400
                    and abs(meta.latitude - latitude) < 1e-7
                    and abs(meta.longitude - longitude) < 1e-7
                    and abs(meta.radius - radius) < 0.01
                ):
                    self._index_errors.pop(entry_id, None)
                    return path
                await self._async_ensure_dirs()
                feed_paths: dict[str, Path] = {}
                try:
                    for feed in GTFS_FEEDS:
                        feed_paths[feed] = await self._async_download_feed(feed, refresh_days)
                    _LOGGER.info(
                        "Building RailRadar index for entry %s at %.5f, %.5f (radius %.0f m)",
                        entry_id,
                        latitude,
                        longitude,
                        radius,
                    )
                    new_meta = await self.hass.async_add_executor_job(
                        build_point_index,
                        feed_paths,
                        latitude,
                        longitude,
                        radius,
                        path,
                    )
                except Exception as err:
                    # A partial feed set must never replace a working index.
                    if path.exists():
                        self._index_errors[entry_id] = str(err)
                        _LOGGER.warning(
                            "RailRadar static refresh failed, keeping the existing index: %s",
                            err,
                        )
                        return path
                    self._index_errors.pop(entry_id, None)
                    raise
                self._index_errors.pop(entry_id, None)
                _LOGGER.info(
                    "RailRadar index ready: %d trips on %d shapes (feed %s)",
                    new_meta.trip_count,
                    new_meta.shape_count,
                    new_meta.feed_version,
                )
                return path


    @property
    def station_map_path(self) -> Path:
        """Return the compact OpenStation name → EVA cache file."""
        return self.cache_dir / "openstation_stations.json"

    async def _async_read_station_directory(self) -> tuple[StationDirectory, float] | None:
        """Read the compact OpenStation directory from disk."""

        def _read() -> tuple[StationDirectory, float] | None:
            try:
                data = json.loads(self.station_map_path.read_text("utf-8"))
                updated_at = float(data.get("updated_at", 0.0))
                directory = StationDirectory.from_json(data)
            except (OSError, ValueError, TypeError):
                return None
            if len(directory) == 0:
                return None
            return directory, updated_at

        return await self.hass.async_add_executor_job(_read)

    async def _async_save_station_directory(
        self, directory: StationDirectory
    ) -> None:
        """Persist the compact OpenStation directory."""
        payload = directory.to_json()
        payload["updated_at"] = time.time()

        def _save() -> None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.station_map_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), "utf-8")
            os.replace(tmp, self.station_map_path)

        await self.hass.async_add_executor_job(_save)

    async def async_ensure_station_directory(self) -> StationDirectory:
        """Return the OpenStation name → EVA directory, refreshing monthly."""
        now = time.time()
        max_age = STATION_MAP_MAX_AGE_DAYS * 86400
        if (
            self._station_cache is not None
            and now - self._station_checked_at <= max_age
        ):
            return self._station_cache
        async with self._station_lock:
            cached = await self._async_read_station_directory()
            if cached is not None:
                directory, updated_at = cached
                if now - updated_at <= max_age:
                    self._station_cache = directory
                    self._station_checked_at = updated_at
                    return directory
            xml_path = self.cache_dir / "openstation_netex.tmp"
            try:
                await self._async_ensure_dirs()
                session = async_get_clientsession(self.hass)
                headers = {"User-Agent": USER_AGENT}
                async with session.get(
                    OPENSTATION_NETEX_URL,
                    headers=headers,
                    timeout=DOWNLOAD_TIMEOUT,
                    auto_decompress=False,
                ) as resp:
                    resp.raise_for_status()
                    await self._async_stream_response(
                        resp, xml_path, "OpenStation"
                    )
                pairs = await self.hass.async_add_executor_job(
                    parse_openstation_netex, xml_path
                )
                directory = StationDirectory(pairs)
                if len(directory) == 0:
                    raise ValueError("OpenStation dataset contained no stations")
                await self._async_save_station_directory(directory)
                self._station_cache = directory
                self._station_checked_at = time.time()
                _LOGGER.info(
                    "OpenStation station directory updated: %d stations", len(directory)
                )
                return directory
            except Exception as err:
                if cached is not None:
                    directory, updated_at = cached
                    _LOGGER.warning(
                        "OpenStation refresh failed, keeping existing station directory: %s",
                        err,
                    )
                    self._station_cache = directory
                    self._station_checked_at = updated_at
                    return directory
                raise
            finally:
                try:
                    xml_path.unlink()
                except FileNotFoundError:
                    pass

    async def async_remove_index(self, entry_id: str) -> None:
        """Remove the cached index for a deleted config entry."""
        self._index_errors.pop(entry_id, None)
        path = self.index_path(entry_id)

        def _remove() -> None:
            for suffix in ("", "-wal", "-shm", "-journal", ".building"):
                try:
                    Path(str(path) + suffix).unlink()
                except FileNotFoundError:
                    pass

        await self.hass.async_add_executor_job(_remove)
