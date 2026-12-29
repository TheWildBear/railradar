# Entwicklung

## Voraussetzungen

- Python 3.13 (für die Testumgebung; Home Assistant selbst nutzt inzwischen Python 3.14)
- Git
- Optional: Home Assistant 2026.2+ zum manuellen Testen
- Kein Android-SDK, kein Docker, kein Node nötig

## Lokale Umgebung

```bash
git clone https://github.com/TheWildBear/railradar.git
cd railradar
python3 -m venv .venv
.venv/bin/pip install \
  pytest-homeassistant-custom-component==0.13.316 \
  pytest-cov gtfs-realtime-bindings==3.0.0 mypy ruff
```

Die Testabhängigkeit zieht Home Assistant 2026.2.3 als Test-Harness. Die Integration selbst verlangt nur `gtfs-realtime-bindings==3.0.0` zur Laufzeit.

## Tests, Lint und Typen

```bash
.venv/bin/pytest -q --cov=custom_components.railradar --cov-report=term-missing
.venv/bin/mypy
.venv/bin/ruff check custom_components tests scripts
.venv/bin/python -m compileall -q custom_components/railradar
```

Aktueller Stand: **115 Tests, 98 % Abdeckung**, jedes Modul über 95 %, mypy strict und ruff ohne Befunde. Die CI führt dieselben Schritte bei jedem Push und Pull Request aus.

### Testaufbau

- `tests/conftest.py` baut zwei synthetische GTFS-Feeds (`fv`, `rv`) mit Shapes, Halten, Kalender, Ausnahmen und einem parallelen Gleis außerhalb des Radius. Daraus entsteht einmal pro Sitzung ein SQLite-Index.
- `tests/test_static_index.*` prüfen Indexaufbau, Grenzfälle (fehlende Distanzen, kaputte Zeilen, Batch-Flush, leere Feeds) und Kalenderlogik.
- `tests/test_rt.py` prüft Protobuf-Parsing, Stop-Delay-Interpolation, Ausfälle und Zeitfelder.
- `tests/test_passages.py` prüft Vorbeifahrten, Filter, Horizont und Kartenpositionen.
- `tests/test_openboards.py` prüft Namensauflösung, NeTEx-Parser, Bahnhofsplanung, Tafelmatching, Merge und HTTP-Client inklusive Auth-/Teilfehlern.
- `tests/test_init.py` prüft unter anderem das `recently_passed`-Fenster, die Live-Übernahme von Optionen ohne Reload, die Erkennung eines geänderten Punkts und den lokalen Karten-Tick (Bewegung ohne Netzwerk/Refresh, Deaktivieren und Neuplanen des Intervalls, keine Schreibvorgänge für stehende Marker).
- `tests/test_live_modes.py` prüft alle Live-Modi im Coordinator: Hybrid-Merge (inkl. parallelem Abruf), 180-s-Intervall, Cache-Fallback, Ausfall-/Erholungspfade, OpenBoards-Auth-Backoff und Reparaturhinweis, Quellenzähler, Diagnose-Schwärzung.
- `tests/test_config_flow.py` und `tests/test_init.py` nutzen die Home-Assistant-Test-Harness für Config Flow, Optionen, Reconfigure, Setup, Entitäten, Aktionen, Reparaturhinweise, Entladen/Entfernen.

Es werden keine echten Netzwerkaufrufe in den Tests gemacht. Der echte OpenStation-Parser wurde zusätzlich manuell gegen den 297-MB-Datensatz geprüft; der OpenBoards-Liveabruf ist wegen des Marketplace-Wartungsmodus noch nicht gegen die echte API getestet.

## Live-Probe ohne Home Assistant

```bash
.venv/bin/python scripts/live_probe.py --lat 48.1416 --lon 11.5360 --radius 150 \
  --cache .cache --limit 5
```

Das Skript lädt die Fahrplan-ZIPs in `--cache`, baut einen Index, holt den freien GTFS-RT-Feed und gibt kommende Züge sowie Kartenpositionen aus. Mit `--rebuild` wird der Index neu gebaut, mit `--no-realtime` nur der Fahrplan verwendet.

## Installation auf einer Testinstanz

1. Ordner `custom_components/railradar` in `<config>/custom_components/` kopieren.
2. Home Assistant neu starten (lädt die Integration und installiert `gtfs-realtime-bindings`).
3. Einstellungen → Geräte & Dienste → Integration hinzufügen → RailRadar.

Bei Änderungen an Python-Modulen reicht ein Neustart von Home Assistant; ein Reload des Konfigurationseintrags lädt keine neuen Module aus dem Dateisystem.

### Logs und Diagnose

- **Einstellungen → System → Protokolle**, nach `RailRadar` filtern. Die Integration loggt einmal pro Zustandswechsel (Echtzeit weg/da, OpenBoards weg/da, GTFS-Lückenfüller weg/da, Indexaktualisierung fehlgeschlagen).
- **Einstellungen → Geräte & Dienste → RailRadar → Diagnose herunterladen** liefert Optionen (API-Key geschwärzt), Indexinfo, Quellenzähler und Beispiele.
- Der Datenstatus-Sensor (`sensor.<punkt>_data_status`) zeigt `realtime`/`schedule_only` und die Attribute `realtime_source`, `openboards_matched`, `gtfs_fill_matched`, `gtfs_fill_age_seconds`, `realtime_error`.

## Release-Prozess

1. `VERSION` in `custom_components/railradar/const.py` und `version` in `manifest.json` erhöhen.
2. `CHANGELOG.md` ergänzen, `README.md` und `docs/quality_scale.md` auf Testanzahl/Abdeckung prüfen.
3. Tests, mypy und ruff lokal laufen lassen.
4. Commit, Tag `vX.Y.Z`, Push nach GitHub; Release im GitHub-UI/`gh release create` anlegen.
5. Auf der eigenen Home-Assistant-Instanz aktualisieren, neu starten und Datenstatus prüfen.

## Debugging-Tipps

- **Setup-Formular leer:** Lag am Location-Selector; die Flow-Felder sind bewusst einfache Zahlenfelder. Bei eigenen Änderungen am Schema darauf achten, dass `NumberSelector`-Steps nicht kleiner als `0.001` sind (`step="any"` für Koordinaten).
- **`ConfigEntryNotReady`:** Der erste Indexaufbau ist fehlgeschlagen oder hat keinen Index erzeugt. Netzwerk zu `download.gtfs.de` prüfen.
- **Dauerhaft `schedule_only`:** `realtime_error` am Datenstatus-Sensor prüfen. Im Modus `openboards` gibt es keinen Fallback; `hybrid` oder `auto` verwenden.
- **OpenBoards-Zuordnung greift nicht:** OpenStation-Verzeichnis aktualisieren (Datei `config/railradar/openstation_stations.json` löschen, Eintrag neu laden), Haltestellennamen und Linienbezeichnungen vergleichen. Fehlende Zuordnungen sind im Hybrid-Modus unkritisch.
- **Kartenmarker fehlen:** Kartenradius > 0, `geo_location_sources: [railradar]` in der Karte, Zug muss unterwegs sein.
