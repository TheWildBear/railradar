"""OpenStation NeTEx name → EVA directory for DB OpenBoards requests.

OpenStation (DB InfraGO, CC0) is downloaded without credentials from
https://bahnhof.de/daten/netex (about 19 MB gzip / 297 MB XML) and parsed in
one streaming pass. Only station names and EVA numbers are kept in a compact
JSON file; the XML file is deleted afterwards. The directory is refreshed
monthly by :class:`~.feed_manager.FeedManager`.

Name matching handles GTFS variants such as ``München Hbf Gl.27-36`` (platform
suffix removed), umlauts/hyphens and optional parenthetical qualifiers.
Ambiguous base names (for example several ``Neustadt`` stations) are never
resolved by the fallback, to avoid querying the wrong station.
"""

from __future__ import annotations

import gzip
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, cast

_LOGGER = logging.getLogger(__name__)

NETEX_NS = "{http://www.netex.org.uk/netex}"
PLATFORM_SUFFIX_RE = re.compile(
    r"\b(?:gl\.?|gleis|bstg\.?|bahnsteig)\s*\d+(?:\s*[-]\s*\d+)?(?:\s*[a-z])?\b.*$"
)
PAREN_RE = re.compile(r"\([^)]*\)")


def normalize_station_name(name: str) -> str:
    """Normalise a station name for matching GTFS stops with DB stations."""
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    text = text.lower().replace("-", " ").replace("/", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def station_name_variants(name: str) -> tuple[str, str | None]:
    """Return the main normalised name and a base name without platform/parens."""
    main = normalize_station_name(name)
    stripped = PLATFORM_SUFFIX_RE.sub("", main).strip()
    base = re.sub(r"\s+", " ", PAREN_RE.sub(" ", stripped)).strip()
    return (stripped or main), (base or None)


def _open_xml(path: Path) -> BinaryIO:
    """Open plain or gzip-compressed XML."""
    with path.open("rb") as handle:
        magic = handle.read(2)
    if magic == b"\x1f\x8b":
        return cast(BinaryIO, gzip.open(path, "rb"))
    return path.open("rb")


def parse_openstation_netex(path: Path) -> list[tuple[str, str]]:
    """Extract ``(station_name, eva)`` pairs from an OpenStation NeTEx file.

    Streams the (large) XML file, keeping memory bounded. The file may be
    gzip-compressed. Returns unique pairs sorted by name.
    """
    pairs: dict[str, tuple[str, str]] = {}
    current: dict[str, Any] | None = None
    depth = 0
    stop_depth = 0
    state = ""
    with _open_xml(path) as handle:
        for event, elem in ET.iterparse(handle, events=("start", "end")):
            tag = elem.tag
            if event == "start":
                depth += 1
                if tag == NETEX_NS + "StopPlace":
                    current = {"eva": None, "name": None}
                    stop_depth = depth
                    state = ""
                elif current is not None and depth == stop_depth + 1 and tag == NETEX_NS + "Name":
                    if current["name"] is None:
                        current["name"] = (elem.text or "").strip()
                elif (
                    current is not None
                    and current["eva"] is None
                    and tag == NETEX_NS + "Key"
                    and state == ""
                ):
                    state = "key"
            else:
                if current is not None:
                    if tag == NETEX_NS + "Key" and state == "key":
                        state = "key_text"
                    elif tag == NETEX_NS + "Key" and state == "key_text":
                        state = ""
                    elif tag == NETEX_NS + "Value" and state == "eva":
                        current["eva"] = (elem.text or "").strip()
                        state = ""
                depth -= 1
                if tag == NETEX_NS + "StopPlace" and current is not None:
                    eva = current.get("eva")
                    name = current.get("name")
                    if (
                        eva
                        and name
                        and re.fullmatch(r"80\d{5}", str(eva))
                        and name not in pairs
                    ):
                        pairs[name] = (name, str(eva))
                    current = None
                    state = ""
                    elem.clear()
            # Key text is only known at the end of a <Key> element.
            if event == "end" and current is not None and tag == NETEX_NS + "Key" and state == "key_text":
                state = "eva" if (elem.text or "").strip() == "EVA" else ""
    return sorted(pairs.values())


@dataclass(slots=True)
class StationDirectory:
    """Bidirectional lookup between normalised station names and EVA numbers."""

    pairs: list[tuple[str, str]] = field(default_factory=list)
    by_name: dict[str, str] = field(init=False, default_factory=dict)
    by_stripped: dict[str, str | None] = field(init=False, default_factory=dict)
    by_base: dict[str, str | None] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        """Build ambiguity-aware lookup tables."""
        for name, eva in self.pairs:
            normalized = normalize_station_name(name)
            if not normalized:
                continue
            self.by_name.setdefault(normalized, eva)
            stripped, base = station_name_variants(name)
            self.by_stripped.setdefault(stripped, eva)
            if base:
                self.by_base[base] = eva if base not in self.by_base else None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> StationDirectory:
        """Restore a directory from the compact cache JSON."""
        stations = data.get("stations") or []
        pairs: list[tuple[str, str]] = []
        for item in stations:
            if isinstance(item, list) and len(item) == 2:
                pairs.append((str(item[0]), str(item[1])))
        return cls(pairs)

    def to_json(self) -> dict[str, Any]:
        """Return a compact JSON-serialisable representation."""
        return {"version": 1, "stations": [[name, eva] for name, eva in self.pairs]}

    def __len__(self) -> int:
        return len(self.pairs)

    def resolve(self, stop_name: str) -> str | None:
        """Resolve a GTFS stop name to a DB EVA number, if unique."""
        stripped, base = station_name_variants(stop_name)
        if stripped in self.by_stripped and self.by_stripped[stripped] is not None:
            return self.by_stripped[stripped]
        normalized = normalize_station_name(stop_name)
        if normalized in self.by_name:
            return self.by_name[normalized]
        if base:
            base_hit = self.by_base.get(base)
            if base_hit is not None:
                return base_hit
        return None
