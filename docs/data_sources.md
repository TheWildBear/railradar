# Datenquellen

RailRadar nutzt ausschließlich öffentlich zugängliche Daten. Diese Seite beschreibt Herkunft, Lizenz, Abruf, Verarbeitung und Grenzen jeder Quelle.

## Übersicht

| Zweck | Quelle | Zugang | Lizenz | Aktualisierung |
|---|---|---|---|---|
| Fahrplan + Streckengeometrie | DELFI über [gtfs.de](https://gtfs.de/de/feeds/): Schienenfernverkehr und Schienenregionalverkehr mit `shapes.txt` | kostenlos, kein Key | CC BY 4.0; `shapes.txt` von OpenStreetMap unter ODbL 1.0 | wöchentlich (Standard), ETag |
| Echtzeit A | [gtfs.de GTFS-RT](https://gtfs.de/de/realtime/) `realtime-free.pb` | kostenlos, kein Key | CC BY-SA 4.0 | alle 10 s seitens gtfs.de; Abruf im Hybrid alle 180 s, sonst pro Refresh |
| Echtzeit B | DB OpenBoards über den [DB API Marketplace](https://developers.deutschebahn.com/) | kostenloser Free-Tarif, `DB-Api-Key` + `DB-Client-Id`, Abo nötig | Nutzungsbedingungen des DB API Marketplace | pro Refresh |
| Bahnhofsverzeichnis | [OpenStation NeTEx](https://bahnhof.de/daten/netex) der DB InfraGO | kostenlos, kein Key | CC0 | monatlich |

## DELFI/gtfs.de-Fahrplan

Die beiden ZIP-Archive `latest-shapes.zip` für Fern- und Regionalverkehr sind zusammen etwa 220 MB groß und enthalten die nächsten 30 Tage. RailRadar lädt sie nur, wenn der Index älter als `static_refresh_days` ist, und nutzt dabei `ETag`/`If-None-Match`.

Wichtige Eigenschaften:

- `shapes.txt` enthält `shape_dist_traveled`; RailRadar nutzt diese Distanz für die Interpolation. Fehlt sie, wird die Luftlinie aufsummiert.
- `stop_times.txt` enthält ebenfalls `shape_dist_traveled`. Die Vorbeifahrtzeit an der Brücke wird linear zwischen Abfahrt am vorherigen Halt und Ankunft am nächsten Halt interpoliert.
- Die `trip_id`s sind nur innerhalb eines Feeds eindeutig; RailRadar präfixiert interne Schlüssel mit `fv:`/`rv:`, lässt die rohe `trip_id` aber für Echtzeitdaten unverändert.
- `calendar.txt`/`calendar_dates.txt` decken reguläre Muster und Ausnahmen ab. Kurzfristige Änderungen erscheinen erst mit der nächsten Fahrplanaktualisierung.

Lizenzhinweise: DELFI e. V. und gtfs.de (CC BY 4.0), OpenStreetMap-Mitwirkende (ODbL 1.0) für `shapes.txt`.

## gtfs.de GTFS-RT

Der freie Stream enthält `TripUpdates` und `ServiceAlerts` für die in der [Anbieterliste](https://gtfs.de/de/realtime/) genannten Verbünde und Unternehmen. Er ist nicht flächendeckend: Züge anderer Betreiber erscheinen mit `realtime: false` und `data_source: schedule`.

RailRadar verarbeitet:

- Verspätungen pro Halt (`arrival.delay`, `departure.delay`) oder absolute Zeiten (`arrival.time`, `departure.time`),
- Gesamtausfälle (`schedule_relationship = CANCELED/DELETED`) und übersprungene Halte,
- optional eine fahrtweite Verspätung (`trip.delay`).

Nicht verwendet werden Fahrzeugpositionen (nicht im Feed enthalten) oder `ServiceAlerts` für eigene Benachrichtigungen.

## OpenStation-Bahnhofsverzeichnis

OpenBoards erwartet EVA-Nummern; der DELFI-Fahrplan liefert nur interne Haltestellen-IDs. OpenStation liefert die Brücke:

- Download von `https://bahnhof.de/daten/netex` (Weiterleitung zur Mobilithek), ca. 19 MB gzip.
- Die Datei wird heruntergeladen, aber **nicht** dauerhaft gespeichert: Der Parser liest sie streaming, extrahiert `(StopPlace-Name, EVA)` und löscht die XML-Datei danach.
- Gespeichert wird `openstation_stations.json` mit 5.654 Bahnhöfen (Stand 27.12.2026), monatlich aktualisiert.
- Namensauflösung: Normalisierung (Kleinschreibung, Umlaute, Bindestriche), Entfernen von Plattformzusätzen wie `Gl.27-36`, optional Klammerzusätze. Mehrdeutige Basisnamen werden nicht aufgelöst.

Bekannte Lücke: Einige GTFS-Haltestellen heißen anders als der DB-Bahnhof (z. B. `München Flughafen Terminal` vs. `Flughafen München`). Solche Halte erhalten keine EVA und werden im OpenBoards-Modus nicht abgefragt; im Hybrid-Modus übernimmt dort GTFS-RT.

## DB OpenBoards

OpenBoards ist der Nachfolger der Bahnhofstafeln im DB API Marketplace. Der Free-Tarif erlaubt 10 Anfragen pro Sekunde, 24/7, ohne zugesicherte Servicezeit. Voraussetzung ist ein DB-Kundenkonto und ein Abonnement des Produkts. Bei HTTP 401/403 pausiert RailRadar weitere OpenBoards-Anfragen für 5 Minuten und zeigt einen Reparaturhinweis; im Hybrid-/Auto-Modus liefert GTFS-RT weiter.

### Ablauf

1. Aus dem Index werden alle Fahrten im erweiterten Vorschaufenster gelesen.
2. Für jede Fahrt werden der Halt vor der Brücke (Abfahrtstafel) und der Halt nach der Brücke (Ankunftstafel) über OpenStation zu EVA-Nummern aufgelöst.
3. Höchstens 60 Bahnhöfe werden abgefragt (die mit den meisten erwarteten Fahrten). Pro Bahnhof und Tafelart entsteht ein `POST` auf `/departures` bzw. `/arrivals` mit:
   - `stopPlaceOrStation.evaNumbers = [eva]`
   - `timeWindow.timeStart = now - 15 min`, `timeEnd = now + max(horizon, 60 min) + 30 min`
   - `maxViaStops = 0`, `maxEntriesPerTransportType = 50`, `languages = ["deu"]`
4. Anfragen laufen mit höchstens 5 parallelen Verbindungen. HTTP 401/403 brechen sofort ab; Fehler einzelner Bahnhöfe werden übersprungen; scheitern alle, wird ein Fehler gemeldet.
5. Abgleich: normalisierter Linienname (`S 1` = `S1`) und Planzeit innerhalb von ±4 Minuten. Bei mehreren Kandidaten gewinnt die kleinste Zeitdifferenz.
6. Verspätung = `time - timeSchedule`. Ein stornierter Eintrag wird als übersprungener Halt behandelt; die Fahrt gilt nur dann als Gesamtausfall, wenn beide Ankerhalte storniert sind.

### Warum nur Ankerhalte?

Ein Zug, der an der Brücke vorbeifährt, ohne dort zu halten, wird trotzdem erfasst: RailRadar fragt die Halte ab, an denen genau dieser Zug tatsächlich hält. Das ist sparsamer als alle Bahnhöfe im Umkreis abzufragen und funktioniert auch für Durchfahrten.

### Grenzen

- Die echte API konnte während der Entwicklung nicht getestet werden, weil der DB API Marketplace im Wartungsmodus war. Die Implementierung folgt der offiziellen OpenAPI-Spezifikation (OpenBoards 1.0.3); Tests verwenden synthetische Antworten.
- Linienname + Planzeit ist eine Heuristik. Ersatzverkehre, umbenannte Linien oder deutlich abweichende Fahrplanzeiten können zu fehlenden Zuordnungen führen.
- Halte ohne EVA-Zuordnung werden nicht abgefragt.
- Der Free-Tarif hat keine Verfügbarkeitsgarantie.

## Hybrid-Modus

Siehe [Architektur](architecture.md#hybrid-merge). Kurz:

- OpenBoards liefert die Daten für zugeordnete Fahrten.
- GTFS-RT bleibt Basis für alle Fahrten und füllt Lücken; Gesamtausfälle aus GTFS-RT bleiben erhalten.
- Der GTFS-RT-Feed wird nur alle `gtfs_fill_interval_seconds` (Standard 180 s) geladen.
- Fällt eine Quelle aus, arbeitet die andere weiter; der zuletzt geladene GTFS-RT-Feed wird bei einem Ausfall weiterverwendet.

## Datenvolumen

| Szenario | Volumen |
|---|---|
| Fahrplan (alle 7 Tage) | ca. 220 MB Download, 100–150 s Indexaufbau auf kräftiger Hardware |
| OpenStation (monatlich) | ca. 19 MB Download, ca. 40 s Parsing, danach gelöscht |
| Hybrid, Lückenfüller 180 s | ca. 76 MB/h GTFS-RT + kleine OpenBoards-Tafeln |
| Hybrid, Lückenfüller 60 s | ca. 225 MB/h |
| Hybrid, Lückenfüller 600 s | ca. 23 MB/h |
| Nur GTFS-RT, Refresh 60 s | ca. 225 MB/h |
| Nur OpenBoards | nur kleine Tafeln, kein GTFS-RT-Feed |

## Nicht abgedeckt

- **Güterzüge:** keine öffentliche Fahrplan- oder Echtzeitquelle in Deutschland.
- **Tram/U-Bahn:** nicht Teil der DELFI-Fern-/Regionalverkehrsfeeds; Tram wäre nur mit dem großen ÖPNV-Feed (1,3 GB) sinnvoll.
- **Sonder-/Museumsfahrten:** nur soweit sie im DELFI-Fahrplan enthalten sind.
- **GPS-Positionen:** nicht öffentlich für alle Züge verfügbar; RailRadar interpoliert entlang der Strecke.

## Namensnennung

Bei Veröffentlichung eigener Auswertungen bitte nennen: DELFI e. V., gtfs.de, OpenStreetMap-Mitwirkende, DB InfraGO (OpenStation/OpenBoards) und – bei Nutzung des freien Echtzeitfeeds – die gtfs.de-Realtime-Lizenz CC BY-SA 4.0.
