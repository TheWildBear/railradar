# Quality-Scale-Nachweis

RailRadar ist eine **Custom Integration**. Home Assistant vergibt die Stufen Bronze, Silver, Gold und Platinum ausschließlich an Integrationen im Core; eine Custom-Integration wird im UI immer als **Custom** angezeigt. Dieses Dokument hält fest, welche Regeln des [Quality Scale](https://www.home-assistant.io/docs/quality_scale/) (Stand 2026.12: 54 Regeln) umgesetzt sind und welche bewusst nicht anwendbar sind. Eine Zertifizierung durch das Core-Team ist damit nicht verbunden.

Legende: ✅ umgesetzt · ➖ nicht anwendbar (begründet) · ⏳ offen

## Bronze (20)

| Regel | Status | Umsetzung |
|---|---|---|
| `action-setup` | ✅ | `railradar.refresh` und `railradar.get_passages` werden in `async_setup` registriert (`__init__.py`). |
| `appropriate-polling` | ✅ | Echtzeit standardmäßig alle 60 s (30–300 s einstellbar), Fahrplan alle 7 Tage (1–14 Tage), ETag für Fahrplan-ZIPs und Echtzeit. |
| `brands` | ✅ | `brand/icon.png`, `brand/logo.png`; für Core wäre zusätzlich ein PR im Brands-Repository nötig. |
| `common-modules` | ✅ | `coordinator.py`, `entity.py`, `const.py`, `models.py`; Datenbeschaffung getrennt in `feed_manager.py`, `gtfs_static.py`, `gtfs_rt.py`, `passages.py`. |
| `config-flow` | ✅ | UI-Flow mit Koordinaten- und Radiusfeldern (bewusst ohne Location-Selector, da dieser im mobilen Formular leer rendern kann), `data_description`, Reconfigure- und Options-Flow. |
| `config-flow-test-coverage` | ✅ | `tests/test_config_flow.py` deckt Erfolg, Validierungsfehler, Verbindungsfehler, Duplikate, Optionen und Reconfigure ab. |
| `dependency-transparency` | ✅ | Einzige Abhängigkeit: `gtfs-realtime-bindings==3.0.0` (Open Source, PyPI). |
| `docs-actions` | ✅ | README-Abschnitt „Aktionen“ und `services.yaml`. |
| `docs-conditions` | ➖ | Integration stellt keine Trigger/Conditions bereit (nur Entitäten und Aktionen). |
| `docs-high-level-description` | ✅ | README „RailRadar“, „Aktueller Umfang“, Datenquellen. |
| `docs-installation-instructions` | ✅ | README „Installation“ und „Einrichtung“. |
| `docs-removal-instructions` | ✅ | README „Deinstallation“; Entfernen löscht auch den Index. |
| `docs-triggers` | ➖ | Keine eigenen Trigger; Event-Entität und Binärsensor sind dokumentiert. |
| `entity-event-setup` | ✅ | Fester Punktmarker und dynamische Zugmarker werden in `geo_location.py` über die Plattform bzw. Coordinator-Listener verwaltet und beim Unload entfernt; keine manuellen Bus-Abos. |
| `entity-unique-id` | ✅ | Alle Entitäten setzen `unique_id` aus Entry-ID und stabilem Schlüssel (Fahrt + Servicedatum bei Markern). |
| `has-entity-name` | ✅ | Statische Entitäten: `_attr_has_entity_name = True`; GeoLocation-Marker tragen ihren Zugnamen (dynamische externe Ereignisse). |
| `runtime-data` | ✅ | Coordinator liegt in `entry.runtime_data`; gemeinsamer FeedManager in `hass.data[DOMAIN]`. |
| `test-before-configure` | ✅ | Config Flow prüft per HEAD, ob Fahrplan-ZIP und Echtzeitfeed erreichbar sind; DB-Zugangsdaten werden optional in den Optionen hinterlegt. |
| `test-before-setup` | ✅ | `async_initial_setup` lädt/indiziert den Fahrplan und wirft bei Fehlern `ConfigEntryNotReady`. |
| `unique-config-entry` | ✅ | Unique ID aus Koordinate (4 Nachkommastellen); Duplikate werden abgefangen, auch bei Reconfigure. |

## Silver (10)

| Regel | Status | Umsetzung |
|---|---|---|
| `action-exceptions` | ✅ | `ServiceValidationError` mit übersetzten Meldungen für unbekannte/nicht geladene Einträge und fehlende Daten. |
| `config-entry-unloading` | ✅ | Plattformen werden entladen, GeoLocation-Marker und Registry-Einträge entfernt, Reparaturhinweis gelöscht. Optionen werden ohne Reload live übernommen; nur ein geänderter Punkt lädt neu.|
| `docs-configuration-parameters` | ✅ | README „Einrichtung“ und `strings.json`/`de.json` beschreiben jede Option. |
| `docs-installation-parameters` | ✅ | README „Einrichtung“ und Datenbeschreibungen im Flow. |
| `entity-unavailable` | ✅ | Coordinator-/Entity-Availability; Echtzeitausfälle führen bewusst nur zu `schedule_only`, nicht zu `unavailable`, solange der Fahrplan verfügbar ist. |
| `integration-owner` | ✅ (Custom) | `codeowners` im Manifest; für eine Core-Einreichung muss ein GitHub-Maintainer eingetragen werden. |
| `log-when-unavailable` | ✅ | Echtzeitausfall einmal als Warning, Wiederkehr einmal als Info; fehlgeschlagene Fahrplanaktualisierung nutzt den alten Index und loggt einmal. |
| `parallel-updates` | ✅ | `PARALLEL_UPDATES = 0` in allen Plattformen (zentraler Coordinator). |
| `reauthentication-flow` | ➖ | Kein Benutzerkonto-Login; der optionale OpenBoards-Key wird in den Optionen geändert. Bei abgelehnten Zugangsdaten greift im Modus `Automatisch` der GTFS-RT-Fallback, sonst ein klarer Fehlerhinweis mit `schedule_only`. |
| `test-coverage` | ✅ | Siehe Abschnitt „Testabdeckung“ unten. |

## Gold (21)

| Regel | Status | Umsetzung |
|---|---|---|
| `devices` | ✅ | Ein Dienst-Gerät pro Punkt mit Name, Hersteller, Modell, Softwareversion und Konfigurations-URL. |
| `diagnostics` | ✅ | `diagnostics.py` mit Einstellungen, Indexinfo, Coordinator-Zustand und Zug-Beispielen; keine Geheimnisse vorhanden. |
| `discovery` | ➖ | Kein netzwerkfähiges Gerät und kein automatisch erkennbarer Cloud-Dienst; der Punkt ist eine Nutzerentscheidung. |
| `discovery-update-info` | ➖ | Keine Discovery vorhanden. |
| `docs-data-update` | ✅ | README „Datenvolumen und Aktualisierung“. |
| `docs-examples` | ✅ | README-Dashboard, Blueprint, Event-Automation. |
| `docs-known-limitations` | ✅ | README „Bekannte Grenzen“. |
| `docs-supported-devices` | ➖ | Kein Gerät; stattdessen listet die README Datenquellen und den abgedeckten Zugumfang. |
| `docs-supported-functions` | ✅ | README „Entitäten“, „Karte und Dashboard“, „Aktionen“. |
| `docs-troubleshooting` | ✅ | README „Fehlerbehebung“ und Abschnitt „DB OpenBoards aktivieren“. |
| `docs-use-cases` | ✅ | README „Automationen“, „Karte und Dashboard“. |
| `dynamic-devices` | ➖ | Geräte werden nur durch den Nutzer angelegt/entfernt; dynamisch sind ausschließlich GeoLocation-Entitäten. |
| `entity-category` | ✅ | Datenstatus-Sensor ist `EntityCategory.DIAGNOSTIC`. |
| `entity-device-class` | ✅ | `SensorDeviceClass.TIMESTAMP` für den nächsten Zug; für Binärsensor/Event passt keine Device-Class. |
| `entity-disabled-by-default` | ➖ | Keine seltenen oder lärmenden Entitäten; die Liste ist der Hauptzweck und standardmäßig aktiv. |
| `entity-translations` | ✅ | Alle Entitäten nutzen `translation_key`; `strings.json`, `translations/en.json`, `translations/de.json`. |
| `exception-translations` | ✅ | Alle `ServiceValidationError`s nutzen `translation_domain` + `translation_key`. |
| `icon-translations` | ✅ | `icons.json` für Sensor, Binärsensor und Event. |
| `reconfiguration-flow` | ✅ | Name, Koordinate und Radius änderbar; Index wird bei geändertem Punkt automatisch neu gebaut. |
| `repair-issues` | ✅ | Reparaturhinweise `no_trips` (kein Zug quert den Kreis), `openboards_auth_failed` (Zugangsdaten abgelehnt, mit 5-Minuten-Backoff) und `static_refresh_failed` (alter Index bleibt aktiv); verschwinden automatisch nach erfolgreicher Aktualisierung. |
| `stale-devices` | ➖ | Geräte gehören fest zu einem Konfigurationseintrag und werden mit diesem entfernt. |

## Platinum (3)

| Regel | Status | Umsetzung |
|---|---|---|
| `async-dependency` | ✅ | Die einzige Abhängigkeit (`gtfs-realtime-bindings`) ist ein reiner Protobuf-Parser ohne I/O und wird im Executor ausgeführt; alle I/O ist asynchron über `aiohttp`. |
| `inject-websession` | ✅ | `async_get_clientsession(self.hass)` in `feed_manager.py`, `coordinator.py`, `config_flow.py`; keine eigenen Sessions. |
| `strict-typing` | ✅ | Alle Module mit `from __future__ import annotations` und vollständigen Annotationen; `mypy --strict` ist in `pyproject.toml` konfiguriert. |

## Testabdeckung

Die Suite unter `tests/` verwendet ausschließlich synthetische GTFS- und GTFS-RT-Daten und läuft ohne Netzwerk. Sie umfasst:

- Geo-Berechnungen und Streckeninterpolation
- Indexaufbau (Korridor, Shapes, Kalender, Ausnahmen, Kategorien)
- GTFS-RT-Parsing, Stop-Delay-Interpolation und Zugausfälle
- Vorbeifahrten, Filter, Horizont, Kartenpositionen
- Config Flow, Options Flow, Reconfigure
- Setup, alle Plattformen, Services, Diagnose, Reparaturhinweis, Entladen/Entfernen
- Fehlerfälle (Echtzeit weg, Fahrplanaktualisierung fehlgeschlagen, leerer Korridor)
- DB OpenBoards: Bahnhofsplanung, Linien-/Zeitabgleich, Ausfall-Erkennung, Authentifizierungsfehler, Teilausfälle, OpenStation-NeTEx-Parser (XML und gzip), automatischer Fallback auf GTFS-RT
- Hybrid: Zusammenführen beider Feeds, Priorität pro Fahrt, Erhalt von GTFS-Gesamtausfahrten, 180-s-Lückenfüller-Intervall, Cache-Fallback, Quellen-Zähler und Ausfall-/Erholungsprotokollierung
- Durchgefahrene Züge: `recently_passed`-Fenster (Standard 3 min, 0 deaktiviert) und separates Karten-Nachlauf-Fenster `map_passed_minutes` (Standard 10 min, 0–30, 0 deaktiviert), `passed`-Flag, `train_status: passed`, Vorrang kommender vor durchgefahrenen Markern, Trennung von kommenden Zügen (nächster Zug, „Zug naht“) und durchgefahrenen Zügen
- Live-Optionen: Speichern von Optionen aktualisiert den Coordinator ohne Reload (Entitäten bleiben verfügbar); nur eine Änderung von Punkt/Radius lädt den Eintrag neu
- Karten-Tick: lokale Marker-Interpolation alle 10 s (einstellbar 0–60 s) ohne Netzwerkzugriffe, Shape-Cache ohne SQLite-Zugriff im Normalfall, keine Schreibvorgänge für unveränderte Marker, sauberes Beenden beim Unload und Neuplanung bei Optionsänderungen
- Fester Punktmarker: Koordinaten, Attribute (`marker_type: point`, `radius`, `gps: false`), Unique ID, kein Umschreiben bei Refresh/Karten-Tick, Verbleib bei Kartenradius 0, Aufräumen beim Unload
- Korrektheit/Resilienz: Halt-Richtung an Zwischenhalten, Teil-Ausfall vs. Gesamtausfall, paralleler Hybrid-Abruf, OpenBoards-Auth-Backoff und Reparaturhinweise, geblockte Download-Schreibvorgänge

Aktueller Stand (29.12.2026): **115 Tests grün, 98 % Gesamtabdeckung**, jedes Modul mindestens 95 % (`coordinator.py`, `feed_manager.py` 95 %; `openstation.py` 96 %; `gtfs_static.py` 97 %; `config_flow.py`, `openboards.py`, `gtfs_rt.py`, `passages.py`, `models.py`, `geo.py`, `geo_location.py` 99 %; `sensor.py`, `binary_sensor.py`, `event.py`, `entity.py`, `diagnostics.py`, `const.py` 100 %). Reproduzierbar mit:

```bash
.venv/bin/pytest -q --cov=custom_components.railradar --cov-report=term-missing
```

Zusätzlich: `ruff check` und `mypy` (strict) ohne Befunde; Live-Test auf Home Assistant 2026.12.3 mit echtem Punkt (Hackerbrücke München): 7.494 indizierte Fahrten, 220 kommende Züge im 120-Minuten-Fenster, 30 Kartenmarker, Echtzeitverspätungen und Event-Auslösung geprüft. Der OpenStation-Parser wurde gegen den echten, 297 MB großen NeTEx-Datensatz getestet (5.654 Bahnhöfe); der OpenBoards-Liveabruf selbst ist wegen des Wartungsmodus des DB API Marketplace und fehlender Zugangsdaten nur gegen synthetische, aus der offiziellen OpenAPI-Spezifikation abgeleitete Antworten getestet.

## Weg zu einem offiziellen Tier

1. Funktionsfähige Custom-Integration mit Praxisnachweis (dieser Stand).
2. Code in ein öffentliches Repository, Tests in CI, PyPI-Paket für den GTFS-Stack (async, injizierte Session, strikte Typen), Maintainer benennen.
3. Doku-Seite im `home-assistant.io`-Repository, Brands-PR, Integration-PR in `home-assistant/core` inklusive `quality_scale.yaml`.
4. Review durch das Core-Team; die Stufe wird erst nach Annahme vergeben. Ein Anspruch darauf besteht nicht.
