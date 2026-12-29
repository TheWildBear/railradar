# Architektur

RailRadar läuft vollständig in Home Assistant. Es gibt kein Backend, keine Datenbank außerhalb von `config/railradar` und keine Cloud des Autors. Dieses Dokument beschreibt, wie die Teile zusammenspielen und warum sie so geschnitten sind.

## Überblick

```text
                        +--------------------------------------+
                        |  Home Assistant Config Entry         |
                        |  data: Name, Koordinaten, Radius     |
                        |  options: Zeithorizont, Karte, Modi  |
                        +------------------+-------------------+
                                           |
                                           v
+----------------------+       +-----------+------------+        +----------------------+
| FeedManager          |<----->| RailRadarCoordinator   |<------>| Entitäten            |
| (einmal pro HA)      |       | (einmal pro Punkt)     |        | sensor, binary_sensor|
|                      |       |                        |        | event, geo_location  |
| - GTFS-ZIPs + ETag   |       | - Index sicherstellen  |        +----------------------+
| - SQLite-Index       |       | - Live-Quelle wählen   |
| - OpenStation-JSON   |       | - Beiträge verschmelzen|
+----------+-----------+       | - Fahrten berechnen    |
           |                   +-----+--------------+---+
           |                         |              |
           v                         v              v
   DELFI/gtfs.de               OpenBoards      gtfs.de GTFS-RT
   (Fahrplan + Shapes)         (DB API)        (freier Feed)
   bahnhof.de (OpenStation)
```

## Module

| Modul | Verantwortung | Threading |
|---|---|---|
| `__init__.py` | Setup/Unload, Aktionen `railradar.refresh` und `railradar.get_passages`, Live-Übernahme von Optionsänderungen (Reload nur bei geändertem Punkt) | Event-Loop |
| `config_flow.py` | UI-Einrichtung, Optionen, Reconfigure, Verbindungstest | Event-Loop |
| `feed_manager.py` | Downloads (GTFS-ZIPs, OpenStation), ETag, Cache, Locks, Index-Lebenszyklus | aiohttp im Loop, Dateiarbeit im Executor |
| `gtfs_static.py` | Streaming-Aufbau des SQLite-Index, Shape- und Fahrtenauswahl | Executor (synchron) |
| `gtfs_rt.py` | Protobuf-Parsing, Stop-Delay-Interpolation, Ausfallerkennung | Executor (synchron) |
| `openstation.py` | NeTEx-Streaming-Parser und Namensauflösung zu EVA-Nummern | Executor (synchron) |
| `openboards.py` | Bahnhofsplanung, HTTP-Client, Tafelmatching, Hybrid-Merge | Planung/Merge im Executor, HTTP asynchron |
| `passages.py` | Vorbeifahrten, Filter, Kartenpositionen | Executor (synchron) |
| `coordinator.py` | Orchestrierung aller Datenabrufe, Reparaturhinweise, Quellenzähler | Event-Loop + Executor |
| `sensor.py` | Nächster Zug, Liste, Datenstatus | Event-Loop |
| `binary_sensor.py` | „Zug naht“ | Event-Loop |
| `event.py` | Durchfahrtsereignis | Event-Loop |
| `geo_location.py` | Fester Punktmarker und dynamische Zugmarker inkl. Aufräumen | Event-Loop |
| `entity.py` | Gemeinsame Basisklasse, Gerätebeschreibung | – |
| `models.py` | Typisierte Datenmodelle | – |
| `geo.py` | Distanz-, Projektions- und Shape-Helfer | – |
| `diagnostics.py` | Diagnose-Download (Key geschwärzt) | Event-Loop |

## Datenfluss einer Aktualisierung

1. **Index:** `FeedManager.async_ensure_index` prüft das Meta-Alter und die Koordinaten des vorhandenen SQLite-Index. Ist er frisch, wird nichts geladen. Sonst werden fehlende/veraltete GTFS-ZIPs bedingt per ETag geladen, der Index in `index_<entry_id>.sqlite.building` gebaut und atomar umbenannt. Ein Fehler lässt einen bestehenden Index unangetastet.
2. **Live-Daten:** `_async_fetch_live` wählt anhand von `live_mode` und vorhandenen Zugangsdaten die Quelle(n).
   - **Hybrid:** OpenBoards wird immer versucht. GTFS-RT wird nur geladen, wenn `now - _gtfs_fetched_at >= gtfs_fill_interval_seconds` (Standard 180 s) oder noch kein Feed vorhanden ist; ist er fällig, laufen beide Abrufe parallel (`asyncio.gather`). Beide Feeds werden in `merge_feeds` zusammengeführt. Abgelehnte OpenBoards-Zugangsdaten pausieren weitere Versuche 5 Minuten und lösen einen Reparaturhinweis aus.
   - **Auto:** OpenBoards mit GTFS-RT-Fallback, nie parallel.
   - **OpenBoards:** nur OpenBoards.
   - **GTFS-RT:** nur der freie Feed, immer im Coordinator-Intervall.
3. **Berechnung:** `compute_from_index` öffnet den Index read-only, lädt Kalender und aktive Fahrten, wendet Echtzeit an und liefert `Passage`-Objekte sowie `TrainPosition`-Marker. Züge, deren geschätzte Vorbeifahrt zwischen 30 Sekunden und `recently_passed_minutes` zurückliegt, tragen `passed=True`: Sie landen in `PointData.recently_passed` statt in `upcoming`, und nur kommende Züge werden an `compute_positions` übergeben.
4. **Zähler:** Der Coordinator zählt, wie viele kommende Züge aus OpenBoards und wie viele aus dem GTFS-RT-Lückenfüller stammen, und wie alt der GTFS-RT-Feed ist.
5. **Lokaler Karten-Tick:** Ein separater `async_track_time_interval`-Timer (Intervall `map_update_seconds`, Standard 10 s) ruft `_async_map_tick` auf. Er berechnet nur Kartenpositionen aus den zwischengespeicherten Passagen, Shapes und dem letzten RT-Feed (`compute_tick_positions`) – ohne HTTP, ohne Passagen-Neuberechnung, ohne Sensor-Updates. Shapes werden in einem Coordinator-Cache gehalten; nur wenn ein Shape fehlt, wird dafür eine SQLite-Verbindung geöffnet. Danach werden ausschließlich die `geo_location`-Marker aktualisiert, und nur wenn sich Position oder Status geändert hat. Der Timer wird beim Unload beendet und bei Optionsänderungen neu geplant.
6. **Optionen live:** Ändert der Nutzer Optionen, ruft der Update-Listener `coordinator.apply_options(entry)` auf und aktualisiert sofort per `async_refresh()` – ohne Entladen/Neuladen der Plattformen. Nur eine Änderung von `entry.data` (Punkt, Radius, Name über „Neu konfigurieren“) führt zu einem Reload mit Index-Neuaufbau.
7. **Entities:** Der Coordinator benachrichtigt seine Listener. Statische Entitäten schreiben ihren Zustand, GeoLocation-Marker werden hinzugefügt/aktualisiert/entfernt, das Event feuert für alle Züge, deren geschätzte Zeit zwischen dem vorherigen und dem aktuellen Update liegt.

## SQLite-Index

Der Index enthält nur den Korridor um einen Punkt. Bei einer belebten Innenstadtbrücke sind das grob 1.000–8.000 Fahrten; die Datenbank ist inklusive der vollständigen Shapes der passierenden Linien typischerweise 20–120 MB groß.

| Tabelle | Inhalt |
|---|---|
| `meta` | Bauzeit, Koordinaten, Radius, Feed-Version, Anzahl Fahrten/Shapes |
| `shapes` | Für passierende Shapes: JSON mit allen Punkten `[lat, lon, dist]` und Kreuzung |
| `trips` | Eine Zeile pro Fahrt mit Linie, Kategorie, Betreiber, Service-ID, Kreuzungsdistanz, interpolierter Vorbeifahrtzeit und Ankerhalten |
| `stops` | Alle Halte jeder gespeicherten Fahrt (Name, Koordinaten, Zeiten, Distanz, Ein-/Ausstieg) |
| `calendar_rules` | Wochenmuster je Service-ID |
| `calendar_exceptions` | Zusatz-/Ausfalltage je Service-ID |

Die Service-IDs sind mit dem Feed-Namespace präfixiert (`rv:`, `fv:`), damit gleiche IDs aus beiden Feeds nicht kollidieren. Rohe GTFS-`trip_id`s bleiben unverändert, weil GTFS-RT und OpenBoards-Matching darauf verweisen.

## Live-Datenmodell

Beide Quellen werden in `RtFeed` überführt:

```text
RtFeed
  timestamp, entity_count
  trips: { gtfs_trip_id: RtTripUpdate }
  sources: { gtfs_trip_id: "openboards" | "gtfs-rt" | "gtfs-rt+openboards" }

RtTripUpdate
  schedule_relationship (0 = fährt, 3 = Gesamtausfall)
  trip_delay (optional)
  stop_updates: [RtStopUpdate]
    stop_sequence, arrival_delay, departure_delay, schedule_relationship
```

- **GTFS-RT** liefert Stop-Updates für viele Halte einer Fahrt.
- **OpenBoards** liefert normalerweise zwei Updates: Abfahrt am Halte vor der Brücke und Ankunft am Halt danach.
- `passages.compute_passages` setzt `data_source` aus `RtFeed.sources`; fehlt ein Eintrag, gilt `gtfs-rt` (reiner GTFS-RT-Feed) bzw. `schedule`.

## Hybrid-Merge

`openboards.merge_feeds(now, openboards_feed, gtfs_feed)`:

1. Basis sind alle GTFS-RT-Fahrten.
2. Für jede OpenBoards-Fahrt:
   - Ist sie nur in OpenBoards vorhanden, wird sie übernommen (`openboards`).
   - Ist die Fahrt in GTFS-RT als **Gesamtausfall** markiert, bleibt dieser Ausfall erhalten.
   - Sonst werden die Stop-Updates zusammengeführt: OpenBoards überschreibt GTFS-RT am selben `stop_sequence`; GTFS-RT-Updates an anderen Halten bleiben erhalten.
   - Neutrale OpenBoards-Hilfsupdates (ohne Verspätung, nicht storniert) überschreiben keine echten GTFS-RT-Updates am selben Halt.
   - Meldet OpenBoards die Fahrt als Gesamtausfall (beide Ankerhalte storniert), wird sie als Ausfall übernommen.
3. Die Quellenkennzeichnung wird entsprechend gesetzt.

## Kartenpositionen

`compute_map_position` nutzt die effektiven Stop-Zeiten (Plan + Verspätung) und die gespeicherte Shape:

- vor Abfahrt: Marker am Startbahnhof, höchstens 5 Minuten vor Abfahrt (`boarding`)
- während eines Aufenthalts: Marker am Halt (`at_stop`)
- zwischen Halten: lineare Interpolation der Distanz entlang der Shape (`en_route` / `approaching` ab 5 Minuten vor Durchfahrt)
- nach Ankunft oder außerhalb des Kartenradius: kein Marker
- nach der geschätzten Vorbeifahrt: Marker läuft weiter mit `passed=True` und `train_status="passed"`, maximal bis `map_passed_minutes` (Standard 10) nach der Vorbeifahrt. `compute_from_index` berechnet Passagen über das größere der Fenster `recently_passed_minutes` und `map_passed_minutes`; die Liste `recently_passed` wird anschließend auf ihr eigenes Fenster beschnitten, die Kartenkandidaten auf das Kartenfenster. `compute_positions` sortiert kommende vor durchgefahrenen Markern und kürzt erst danach auf `max_map_trains`.

Die Position ist eine Schätzung entlang der richtigen Strecke, kein GPS.

Zusätzlich legt der GeoManager einmalig einen festen Punktmarker (`<Name> (Punkt)`, `unique_id = <entry_id>_point`, `source = railradar`, Attribute `marker_type: point`, `radius`, `gps: false`) an den konfigurierten Koordinaten an. Er hängt nicht von `PointData.map_trains` ab, wird weder von Refresh noch Karten-Tick neu geschrieben, zählt nicht zu `max_map_trains` und bleibt auch bei Kartenradius 0 sichtbar. Beim Unload wird er wie die Zugmarker entfernt; „Neu konfigurieren“ lädt den Eintrag neu und legt ihn an den neuen Koordinaten an.

## Entscheidungen und Grenzen

- **Kein `device_tracker`:** Züge sind keine Geräte. `geo_location` ist das vorgesehene Modell für externe Ereignisse mit Ort und verschwindet wieder.
- **Kein Karten-Selector im Setup:** Der Location-Selector renderte im mobilen Formular leer; einfache Zahlenfelder sind robuster.
- **OpenBoards nur an Ankerhalten:** Statt alle Bahnhöfe im Umkreis abzufragen, werden die tatsächlichen Nachbarhalte jeder Fahrt genutzt. Das hält die Anfragen klein und erfasst auch Züge, die an der Brücke nicht halten.
- **Kein Hintergrund-Job außerhalb von HA:** Aktualisierungen laufen über den Coordinator, solange Home Assistant läuft; nach einem Neustart wird der Index sofort weiterverwendet.
- **Keine Güterzüge:** Dafür gibt es keine öffentliche Fahrplan-/Echtzeitquelle (siehe [Datenquellen](data_sources.md)).
- **Custom Integration:** Die Quality-Scale-Regeln sind umgesetzt, ein offizielles Badge gibt es aber nur für Core-Integrationen (siehe [Quality Scale](quality_scale.md)).
