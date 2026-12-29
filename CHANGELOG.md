# Changelog

Alle nennenswerten Änderungen an RailRadar. Das Format orientiert sich an [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), die Versionen folgen [Semantic Versioning](https://semver.org/lang/de/).

## [0.6.0] – 2026-12-29

### Hinzugefügt

- **Fester Punktmarker auf der Karte:** Der in der Einrichtung festgelegte Standort (Name aus dem Eintrag, z. B. „Brücke Hauptstraße (Punkt)“) erscheint als dauerhafte `geo_location`-Entität mit `source: railradar` auf der Karte – automatisch in bestehenden Karten mit `geo_location_sources: [railradar]`, alternativ als einzelne Entität wählbar.
- Der Punktmarker trägt `marker_type: point`, `radius` (Erkennungsradius in Metern) und `gps: false`; er bleibt unabhängig von Zug-Updates, Karten-Tick, Kartenradius und `max_map_trains` stehen und wird beim Entladen/Entfernen sauber aufgeräumt. Nach „Neu konfigurieren“ erscheint er an den neuen Koordinaten.

### Tests

- 115 Tests (neu: fester Punktmarker inkl. Koordinaten, Attribute, stabilem Zustand bei Refresh/Tick und Verbleib bei Kartenradius 0), 98 % Abdeckung, mypy strict und ruff ohne Befunde.

## [0.5.1] – 2026-12-29

### Behoben

- **Richtung haltender Züge:** An Zwischenhalten nutzt der Kartenmarker jetzt die Streckenrichtung am aktuellen Halt statt am ersten Halt. Auch beim Boarding am Startbahnhof wird die Richtung aus der Shape-Geometrie abgeleitet.
- **Ausfallerkennung bei Teil-Updates:** GTFS-RT-Updates, die nur einzelne übersprungene Halte melden, markieren nicht mehr die ganze Fahrt als Ausfall. Ein Zug gilt nur dann als Gesamtausfall, wenn der Trip selbst storniert ist oder tatsächlich alle Halte der Fahrt übersprungen werden.

### Geändert

- **Hybrid-Refresh parallelisiert:** Ist der GTFS-RT-Lückenfüller fällig, werden OpenBoards und GTFS-RT gleichzeitig abgerufen, statt nacheinander. Das verkürzt die Aktualisierungsdauer.
- **OpenBoards-Fehlerbackoff:** Bei abgelehnten Zugangsdaten (HTTP 401/403) pausieren weitere OpenBoards-Anfragen für 5 Minuten; eine geänderte Option setzt die Pause zurück. Im Hybrid-/Auto-Modus läuft GTFS-RT weiter.
- **Neue Reparaturhinweise:** Abgelehnte OpenBoards-Zugangsdaten und fehlgeschlagene Fahrplanaktualisierungen (mit weiterverwendetem altem Index) erscheinen unter „Reparaturen“ und verschwinden nach erfolgreicher Aktualisierung.
- **Effizientere Downloads:** Antworten werden in 4-MB-Blöcken geschrieben statt bei jedem 256-KB-Netzwerkchunk die Datei zu öffnen und zu schließen.
- **Karten-Tick ohne SQLite:** Sind alle benötigten Shapes im Speicher-Cache, öffnet der lokale Karten-Tick keine SQLite-Verbindung mehr.

### Tests

- 114 Tests (neu: Richtungs-Regression, Teil-Ausfall-Regression, OpenBoards-Backoff/Reparaturhinweis, paralleler Hybrid-Abruf, Cache-only-Karten-Tick), 98 % Abdeckung, mypy strict und ruff ohne Befunde.

## [0.5.0] – 2026-12-28

### Hinzugefügt

- **Lokale Kartenaktualisierung:** Kartenmarker werden zwischen den Datenabrufen entlang der Strecke neu interpoliert – ohne zusätzliche Netzwerkanfragen.
- Neue Option **„Kartenaktualisierung“** (`map_update_seconds`): 0–60 s, **Standard 10 s**; `0` schaltet die Zwischenaktualisierung aus.
- Shape-Cache im Coordinator: Der Tick liest nur neu benötigte Shapes aus SQLite; keine Passagen-, Sensor- oder Event-Neuberechnung.
- Datenstatus-Attribut `map_update_seconds` (über den Coordinator/Optionswert abrufbar; `map_passed_minutes` bleibt).

### Geändert

- Marker werden nur geschrieben, wenn sich Position, Name, Distanz oder Attribute geändert haben (stehende Züge erzeugen keine Updates).
- Der Karten-Timer wird beim Unload beendet und bei Änderungen von `map_update_seconds` live neu geplant.
- Hinweis in der Doku: Viele Marker-Bewegungen erzeugen Recorder-/History-Einträge; `geo_location` ggf. im Recorder ausschließen.

## [0.4.1] – 2026-12-28

### Hinzugefügt

- **Durchgefahrene Züge bleiben auf der Karte:** Nach der geschätzten Vorbeifahrt läuft der `geo_location`-Marker weiter, solange der Zug im Kartenradius und nicht am Ziel ist – bis zu `map_passed_minutes` nach der Vorbeifahrt.
- Neue Option **„Durchgefahrene Züge auf der Karte weiterführen für“** (0–30 min, Standard 10; 0 entfernt Marker direkt nach der Durchfahrt).
- Marker-Attribute `passed` und `train_status: "passed"` nach der Vorbeifahrt; `map_passed_minutes` am Datenstatus-Sensor.

### Geändert

- Kartenfenster (`map_passed_minutes`) und Listenfenster (`recently_passed_minutes`) sind unabhängig. Die Passagen werden über das größere der beiden Fenster berechnet.
- `compute_positions` sortiert kommende Züge vor durchgefahrene; bei `max_map_trains` verdrängen durchgefahrene Marker keine anstehenden Züge.

## [0.4.0] – 2026-12-28

### Hinzugefügt

- **Gerade durchgefahrene Züge:** Der Sensor „Anstehende Züge“ enthält zusätzlich das Attribut `recently_passed` mit Zügen, deren geschätzte Vorbeifahrt zwischen 30 Sekunden und der eingestellten Nachlaufzeit zurückliegt (`passed: true`).
- Neue Option **„Durchgefahrene Züge anzeigen für“** (0–10 min, Standard 3; 0 schaltet das Fenster aus).
- `recently_passed_total` und `recently_passed_minutes` am Datenstatus-Sensor sowie Beispiele in der Diagnose.
- Dashboard-Beispiel und README zeigen „Gerade durchgefahren“ an.

### Geändert

- **Optionen werden live übernommen:** Änderungen an Zeithorizont, Listengröße, Vorlaufzeit, Nachlaufzeit, Kartenradius/-anzahl, Aktualisierungsintervall, Kategorien, Live-Modus, Zugangsdaten und Lückenfüller-Intervall aktualisieren den Coordinator sofort, ohne den Konfigurationseintrag neu zu laden. Entitäten bleiben dadurch verfügbar; die bisherige 10–15-sekündige `unavailable`-Pause beim Speichern entfällt.
- Ein geänderter Punkt/Radius (Neu konfigurieren) lädt den Eintrag weiterhin neu, da der SQLite-Index neu gebaut werden muss.
- `next_train`, Binärsensor „Zug naht“ und Kartenmarker berücksichtigen weiterhin nur kommende Züge.

## [0.3.0] – 2026-12-27

### Hinzugefügt

- **Hybrid-Live-Modus** als Standard: DB OpenBoards ist die Hauptquelle, der freie GTFS-RT-Feed dient als Lückenfüller.
- Einstellbares **GTFS-RT-Lückenfüller-Intervall** (60–600 s, Standard 180 s).
- Zusammenführung beider Feeds mit Quellenpriorität pro Fahrt: OpenBoards überschreibt GTFS-RT für zugeordnete Fahrten; GTFS-RT-Gesamtausfahrten bleiben erhalten; neutrale OpenBoards-Hilfsupdates überschreiben keine echten GTFS-RT-Verspätungen.
- Datenstatus-Attribute `openboards_matched`, `gtfs_fill_matched`, `gtfs_fill_age_seconds` und `realtime_source: hybrid`.
- Pro-Zug-Attribut `data_source` mit `openboards`, `gtfs-rt`, `gtfs-rt+openboards` oder `schedule`.
- Automatische Wiederaufnahme und einmalige Protokollierung von Ausfällen/Erholung für OpenBoards und GTFS-RT-Lückenfüller.
- Cache-Fallback: Fällt GTFS-RT im Hybrid-Modus aus, wird der zuletzt geladene Feed weiterverwendet.
- Architektur-, Datenquellen- und Entwicklungsdokumentation, Changelog, Contributing-, Security-Dokument und GitHub-CI.

### Geändert

- `Hybrid` ist der Standardmodus; `Automatisch` bleibt als „OpenBoards mit Fallback, nie parallel“ erhalten.
- Ohne DB-Zugangsdaten verhält sich `Hybrid` wie der reine GTFS-RT-Modus und lädt den Feed bei jedem Refresh.
- Modul-Dokumentationen und Kommentare in allen Integrationsmodulen ausgebaut.

## [0.2.0] – 2026-12-27

### Hinzugefügt

- Optionaler **DB-OpenBoards-Modus** mit `DB-Api-Key` und `DB-Client-Id` in den Optionen (Free-Tarif, 10 Anfragen/s).
- OpenStation-NeTEx-Parser und automatisch geladenes, monatlich aktualisiertes Bahnhofsverzeichnis (Name → EVA).
- Bahnhofsplanung an den tatsächlichen Nachbarhalten jeder Fahrt, Tafelmatching über Linie + Planzeit (±4 min), vorsichtige Ausfallerkennung.
- Live-Modi `automatisch`, `nur DB OpenBoards`, `nur GTFS-RT`.
- Automatischer Fallback auf GTFS-RT bei OpenBoards-/OpenStation-Ausfall im Modus `Automatisch`.
- API-Key-Schwärzung in der Diagnose; Passwortfeld in den Optionen; Schalter zum Löschen der Zugangsdaten.

## [0.1.0] – 2026-12-27

### Hinzugefügt

- Erste Version der Custom Integration für Home Assistant.
- Punktbasierte Erkennung über verschachtelte GTFS-Shapes (Fern- und Regionalverkehr inkl. S-Bahn) mit SQLite-Korridorindex.
- Nächste Züge mit Linie, Kategorie, Betreiber, Richtung, Ziel, Planzeit, Verspätung und Quelle.
- Live-Kartenmarker als `geo_location`-Entitäten mit `source: railradar`.
- Sensoren `next_train`, `upcoming_trains`, `data_status`, Binärsensor `train_approaching`, Event `train_passage`.
- Aktionen `railradar.refresh` und `railradar.get_passages`, Blueprint „Zug naht“, Dashboard-Beispiele.
- Qualitätsmerkmale: Config/Options/Reconfigure Flow, Diagnostics, Reparaturhinweis bei leerem Korridor, Übersetzungen (en/de), Icons, strikte Typisierung, 67 Tests.
- Setup-Formular mit einfachen Koordinatenfeldern statt Location-Selector (behebt leeres Formular in der mobilen App).

[0.6.0]: https://github.com/TheWildBear/railradar/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/TheWildBear/railradar/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/TheWildBear/railradar/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/TheWildBear/railradar/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/TheWildBear/railradar/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/TheWildBear/railradar/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/TheWildBear/railradar/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/TheWildBear/railradar/releases/tag/v0.1.0
