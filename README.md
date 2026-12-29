# RailRadar

[![CI](https://github.com/TheWildBear/railradar/actions/workflows/ci.yml/badge.svg)](https://github.com/TheWildBear/railradar/actions/workflows/ci.yml)
[![GitHub release](https://img.shields.io/github/v/release/TheWildBear/railradar)](https://github.com/TheWildBear/railradar/releases)
[![License: MIT](https://img.shields.io/badge/code-MIT-blue.svg)](LICENSE)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.2%2B-41BDF5.svg)](https://www.home-assistant.io/)
[![Quality Scale](https://img.shields.io/badge/Quality%20Scale-Platinum--orientiert-2E7D32.svg)](docs/quality_scale.md)

RailRadar ist eine Home-Assistant-Custom-Integration, die zeigt, welche Züge in den nächsten Minuten an einem frei wählbaren Punkt in Deutschland vorbeikommen – zum Beispiel an einer Brücke. Zusätzlich werden die Züge, die auf dem Weg zu diesem Punkt sind, so live wie mit offenen Daten möglich auf der Home-Assistant-Karte dargestellt.

- **Punkt statt Bahnhof:** Jede Fahrplanstrecke zählt, die den gewählten Kreis (Standard 150 m) quert – auch wenn der Zug dort nicht hält.
- **Die nächsten 5 Züge** (einstellbar 1–20) mit Linie, Kategorie, Betreiber, Richtung, Start/Ziel, Planzeit, geschätzter Zeit, Verspätung und Datenquelle. Gerade durchgefahrene Züge bleiben standardmäßig 3 Minuten als „recently_passed“ sichtbar.
- **Karte:** Der festgelegte Standort erscheint als fester Punktmarker (`<Name> (Punkt)`) und die Züge, die den Punkt in den nächsten Minuten passieren, als `geo_location`-Marker auf der eingebauten Karte. Gerade durchgefahrene Züge bleiben dort standardmäßig noch 10 Minuten sichtbar (`passed: true`, `train_status: passed`), solange sie im Kartenradius und nicht am Ziel sind. Die Zugmarker werden standardmäßig alle **10 Sekunden** lokal zwischen den Datenabrufen interpoliert (`map_update_seconds`), ohne zusätzliche Netzwerkanfragen.
- **Automationen:** Binärsensor „Zug naht“, Event „Zugdurchfahrt“ und ein Blueprint für Benachrichtigungen.
- **Ohne Zugangsdaten:** nutzt die offenen DELFI-/gtfs.de-Fahrplandaten und den freien GTFS-Realtime-Stream.
- **Mit DB-API-Marketplace-Zugang:** Hybrid-Modus mit DB OpenBoards als Hauptquelle und GTFS-RT als Lückenfüller (Intervall einstellbar, Standard 180 s).
- **Kein Backend, keine Cloud des Autors:** Home Assistant spricht direkt mit gtfs.de, bahnhof.de und – falls konfiguriert – apis.deutschebahn.com.

**Dokumentation:** [Architektur](docs/architecture.md) · [Datenquellen](docs/data_sources.md) · [Entwicklung](docs/development.md) · [Quality Scale](docs/quality_scale.md) · [Changelog](CHANGELOG.md) · [Beitragen](CONTRIBUTING.md) · [Sicherheit](SECURITY.md)

## Aktueller Umfang

| Thema | Status |
|---|---|
| ICE/IC/EC, RE/RB/IRE, S-Bahn, Privatbahnen auf der schweren Schiene | ✅ deutschlandweit im Fahrplan |
| Nächste Züge an Koordinate + Radius | ✅ |
| Live-Karte im Radius um den Punkt | ✅ (interpolierte Position, kein GPS) |
| Verspätungen, Ausfälle, Zusatzhalte | ✅ soweit im GTFS-RT-Feed enthalten |
| Güterzüge | ❌ Backlog – keine öffentliche Datenquelle; spätere lokale Erkennung am Punkt denkbar |
| Tram | ❌ optionaler Backlog (eigener, sehr großer ÖPNV-Datensatz nötig) |
| U-Bahn | ❌ nicht vorgesehen |
| DB OpenBoards + GTFS-RT | ✅ Hybrid (Standard mit Zugangsdaten): OpenBoards als Hauptquelle, GTFS-RT als Lückenfüller; weitere Modi: nur OpenBoards, nur GTFS-RT, OpenBoards mit Fallback |

## Datenquellen und Lizenz

| Zweck | Quelle | Lizenz |
|---|---|---|
| Fahrplan + Streckengeometrie | [gtfs.de](https://gtfs.de/de/feeds/) – Schienenfernverkehr und Schienenregionalverkehr mit `shapes.txt`, bereitgestellt von DELFI e. V. | CC BY 4.0 |
| Streckengeometrie (`shapes.txt`) | OpenStreetMap-Mitwirkende, aufbereitet von gtfs.de | ODbL 1.0 |
| Echtzeit (Standard/Fallback) | [gtfs.de GTFS-RT](https://gtfs.de/de/realtime/) (`realtime-free.pb`) | CC BY-SA 4.0 |
| Echtzeit (optional) | DB OpenBoards der DB InfraGO über den DB API Marketplace (Free-Tarif, 10 Anfragen/s) | DB-API-Marketplace-Nutzungsbedingungen |
| Bahnhofsverzeichnis für OpenBoards | [OpenStation NeTEx](https://bahnhof.de/daten/netex) der DB InfraGO | CC0 |

Die Integrationsdokumentation und die Diagnose enthalten die Namensnennung. Bei einer Veröffentlichung eigener Auswertungen bitte DELFI, gtfs.de und OpenStreetMap nennen.

## Installation

### Variante A: Home Assistant Marketplace (früher HACS)

1. **Home Assistant Marketplace** öffnen → **Integrationen** → Drei-Punkte-Menü → **Benutzerdefiniertes Repository hinzufügen**.
2. Repository-URL `https://github.com/TheWildBear/railradar` eintragen, Typ **Integration**.
3. „RailRadar“ installieren und Home Assistant neu starten.

> **Hinweis zur Datei `hacs.json`:** Der Marketplace hat den alten Namen HACS ersetzt; die Metadatendatei im Repository heißt aus Kompatibilitätsgründen weiterhin `hacs.json`. In der Oberfläche und in der Dokumentation wird ausschließlich vom **Home Assistant Marketplace** gesprochen.

Voraussetzung ist ein öffentliches Git-Repository, das der Marketplace erreichen kann. Für die lokale Installation siehe Variante B.

### Variante B: Manuell

1. Ordner `custom_components/railradar` in den Home-Assistant-Konfigurationsordner (`/config/custom_components/railradar`) kopieren.
2. Home Assistant neu starten. Die Abhängigkeit `gtfs-realtime-bindings==3.0.0` wird beim ersten Laden automatisch installiert.
3. **Einstellungen → Geräte & Dienste → Integration hinzufügen → RailRadar**.

## Einrichtung

1. **Koordinaten:** Breitengrad und Längengrad des Punktes (z. B. der Brücke) in Dezimalgrad eintragen. Die Felder sind mit den Home-Koordinaten vorbelegt; Koordinaten bekommst du z. B. per Rechtsklick in Google Maps oder OpenStreetMap. Der **Erkennungsradius** (20–2000 m, Standard 150 m) bestimmt, welche Strecken als „an diesem Punkt vorbei“ gelten.
2. **Name:** z. B. „Brücke Hauptstraße“.
3. Nach dem Anlegen lädt RailRadar einmalig etwa 220 MB Fahrplandaten und baut einen lokalen Index nur für den Korridor um den Punkt. Das dauert je nach Hardware einige Minuten; danach ist der Punkt sofort nutzbar. Der Index wird standardmäßig nur alle 7 Tage erneuert.
4. **Optionen** (jederzeit änderbar):
   - Vorschauzeitraum (10–360 min, Standard 120)
   - Züge in der Liste (1–20, Standard 5)
   - Vorlaufzeit „Zug naht“ (1–60 min, Standard 5)
   - Durchgefahrene Züge anzeigen für (0–10 min, Standard 3; 0 = aus) – betrifft die Liste `recently_passed`
   - Durchgefahrene Züge auf der Karte weiterführen für (0–30 min, Standard 10; 0 = aus) – betrifft Kartenmarker
   - Kartenradius (0–50 km, Standard 20; 0 = Karte aus)
   - maximale Züge auf der Karte (1–100, Standard 30)
   - Kartenaktualisierung (0–60 s, Standard 10; 0 = nur beim Daten-Refresh) – lokale Marker-Interpolation ohne Netzwerkabfragen
   - Echtzeit-Aktualisierungsintervall (30–300 s, Standard 60)
   - Fahrplan-Aktualisierung (1–14 Tage, Standard 7)
   - Zugkategorien: Fernverkehr, Regionalverkehr, S-Bahn, Sonstige
   - Live-Datenquelle: `Hybrid` (Standard, empfohlen), `Automatisch`, `Nur DB OpenBoards` oder `DELFI / GTFS-RT`
   - GTFS-RT-Lückenfüller-Intervall (60–600 s, Standard 180 s; nur im Hybrid-Modus)
   - DB Client-ID und DB API-Key (nur für OpenBoards)
   - Fallback auf GTFS-RT bei OpenBoards-Ausfall (nur im Modus `Automatisch`)
   - Gespeicherte DB-Zugangsdaten löschen

### DB OpenBoards aktivieren

1. Im [DB API Marketplace](https://developers.deutschebahn.com/) mit DB-Kundenkonto anmelden, eine Anwendung anlegen und das Produkt **OpenBoards** mit dem **Free-Tarif** abonnieren.
2. **Client-ID** und **DB-Api-Key** aus der Anwendung notieren.
3. In Home Assistant: **Einstellungen → Geräte & Dienste → RailRadar → Konfigurieren**.
4. Live-Datenquelle `Hybrid` (Standard) wählen, Client-ID und API-Key eintragen, speichern. Ohne Zugangsdaten verhält sich `Hybrid` wie der reine GTFS-RT-Modus.
5. Beim ersten Abruf lädt RailRadar einmalig das OpenStation-Bahnhofsverzeichnis (ca. 19 MB gzip, monatlich aktualisiert) und legt es kompakt unter `config/railradar/openstation_stations.json` ab.

**So arbeitet der Hybrid-Modus:**

- **OpenBoards** wird bei jedem Refresh (Standard 30–60 s) für die Nachbarhalte der kommenden Züge abgefragt. Zugeordnete Züge erhalten ihre Verspätung/Ausfälle aus OpenBoards.
- **GTFS-RT** wird zusätzlich als Lückenfüller geladen, standardmäßig nur alle **180 s** (einstellbar 60–600 s). Züge, die OpenBoards nicht zuordnen konnte, sowie Ausfälle, die nur GTFS-RT meldet, kommen aus diesem Feed.
- Eine von GTFS-RT gemeldete Gesamtausfahrt bleibt erhalten; OpenBoards-Daten überschreiben nur die passenden Halte.
- Fällt OpenBoards aus, liefert GTFS-RT weiter alle Züge. Fällt GTFS-RT aus, bleiben die OpenBoards-Züge live und der zuletzt geladene GTFS-RT-Feed wird als Lückenfüller weiterverwendet.
- Der Datenstatus-Sensor zeigt `realtime_source: hybrid`, `openboards_matched`, `gtfs_fill_matched` und `gtfs_fill_age_seconds`.

Die Zugangsdaten liegen im Konfigurationseintrag (`.storage/core.config_entries`), das API-Key-Feld ist ein Passwortfeld, und die Diagnose gibt den Key nur als `**REDACTED**` aus. Ein leeres API-Key-Feld beim Speichern behält den bisherigen Key; zum Entfernen beider Zugangsdaten dient der Schalter „Gespeicherte DB-Zugangsdaten löschen“. Die App nutzt den Schlüssel nur für `apis.deutschebahn.com` (OpenBoards); `bahnhof.de` (OpenStation) benötigt keinen Schlüssel.

**Wie OpenBoards angefragt wird:** RailRadar ermittelt aus dem Fahrplan die nächstgelegenen Halte vor und nach der Brücke der kommenden Züge, löst deren Namen über das OpenStation-Verzeichnis zu EVA-Nummern auf und fragt nur für diese Bahnhöfe Abfahrts- bzw. Ankunftstafeln ab (höchstens 60 Bahnhöfe, 5 parallele Anfragen). Die Tafeleinträge werden über Linienname und Planzeit (±4 Minuten) den Fahrten zugeordnet. Das ist deutlich sparsamer als der deutschlandweite GTFS-RT-Feed.

Optionen werden **sofort live übernommen** – die Entitäten bleiben dabei verfügbar (kein Reload, keine `unavailable`-Pause). Über **Konfigurieren → Neu konfigurieren** lassen sich Name, Koordinaten und Radius ändern; nur dabei wird der Eintrag neu geladen, weil bei geändertem Punkt oder Radius der Index neu aufgebaut wird.

## Entitäten

Die Entitäten werden unter einem Gerät pro Punkt angelegt, z. B. `Test Bridge`.

| Entität | Typ | Bedeutung |
|---|---|---|
| `sensor.<punkt>_next_train` | Sensor (Zeitstempel) | Geschätzte Vorbeifahrt des nächsten Zuges; Details als Attribute |
| `sensor.<punkt>_upcoming_trains` | Sensor (Anzahl) | Anzahl kommender Züge; Attribut `trains` enthält die nächsten N Züge, `recently_passed` die gerade durchgefahrenen Züge (`passed: true`) |
| `sensor.<punkt>_data_status` | Diagnose-Sensor | `realtime` oder `schedule_only`, plus Fehler, Datenalter, Indexinfo, `recently_passed_total` |
| `binary_sensor.<punkt>_train_approaching` | Binärsensor | `on`, sobald der nächste Zug innerhalb der Vorlaufzeit ist |
| `event.<punkt>_train_passage` | Event | Feuert `passing`, wenn die geschätzte Vorbeifahrt erreicht ist |
| `geo_location.<punkt>_punkt` | GeoLocation | Fester Marker für den konfigurierten Punkt; immer auf der Karte, solange die Integration geladen ist |
| `geo_location.*` | GeoLocation | Dynamische Zugmarker auf der Karte; verschwinden, wenn der Zug den Kartenradius verlässt |

### Attribute eines Zuges

```yaml
trip_id: "rv:T_RE"          # stabile Kennung der Fahrt (Feed:GTFS-trip_id)
line: "RE1"
category: "RE"               # ICE, IC, EC, RE, RB, IRE, S, ...
category_group: "regional"   # long_distance, regional, sbahn, other
operator: "DB Regio AG Bayern"
origin: "München Hbf"
destination: "Mühldorf"
direction: "E"               # Himmelsrichtung an der Brücke (N, NE, E, ...)
bearing: 92.4
planned: "2026-12-27T07:14:30+00:00"
estimated: "2026-12-27T07:16:10+00:00"
delay_seconds: 100
cancelled: false
realtime: true
data_source: "gtfs-rt"       # oder "schedule"
```

Die GeoLocation-Marker enthalten zusätzlich `latitude`, `longitude`, `gps: false`, `next_stop`, `train_status` (`boarding`, `at_stop`, `en_route`, `approaching`, `passed`), `passed` und `distance_to_point_km`.

Der feste Punktmarker heißt `<Name> (Punkt)` (Entität z. B. `geo_location.test_bridge_punkt`) und trägt `latitude`, `longitude`, `gps: false`, `marker_type: point` sowie `radius` (Erkennungsradius in Metern). Er steht unabhängig von Zug-Updates, Kartenradius und `max_map_trains` still auf der Karte und wird nur beim Entladen/Entfernen der Integration bzw. beim Neuaufbau nach „Neu konfigurieren“ neu angelegt. Einen Radius-Kreis kann die Standard-Kartenkarte nicht zeichnen; der Radius ist als Attribut verfügbar.

Ein Zug, dessen geschätzte Vorbeifahrt länger als 30 Sekunden zurückliegt, gilt nicht mehr als kommend. Er bleibt aber bis zu `recently_passed_minutes` (Standard 3) im Attribut `recently_passed` des Zugliste-Sensors erhalten, mit `passed: true`. `next_train` und der Binärsensor „Zug naht“ verwenden weiterhin nur echte kommende Züge. Hintergrund: Bei Durchfahrten ohne Zwischenhalt kann die lineare Interpolation zwischen zwei Halten um einige Sekunden bis eine knappe Minute danebenliegen; so bleibt der Zug trotzdem identifizierbar.

**Karte:** Durchgefahrene Züge behalten ihren Kartenmarker bis zu `map_passed_minutes` (Standard 10, einstellbar 0–30). Der Marker läuft auf der Strecke weiter, solange der Zug im Kartenradius und noch nicht am Ziel ist. Kommende Züge haben immer Vorrang: Bei Erreichen von `max_map_trains` werden zuerst alle kommenden Marker gezeigt, durchgefahrene füllen nur verbleibende Plätze auf. `map_passed_minutes: 0` entfernt Marker direkt nach der Durchfahrt (nach der 30-Sekunden-Kulanz).

**Flüssige Marker ohne mehr Netzlast:** `map_update_seconds` (Standard 10, 0–60, 0 = aus) bewegt die Kartenmarker zwischen den Datenabrufen lokal entlang der Strecke. Der Tick nutzt die zwischengespeicherten Shapes, das zuletzt geladene Echtzeitfeed-Objekt und die aktuelle Uhrzeit; es gibt keine HTTP-Anfrage und keine Neuberechnung der Zuglisten. Nur `geo_location`-Marker werden aktualisiert, und auch nur dann, wenn sich Position oder Status geändert haben. Die Daten bleiben so frisch wie der letzte Daten-Refresh; Verspätungsänderungen korrigiert der nächste Datenabruf. Hinweis: Jede Marker-Bewegung ist eine Zustandsänderung und landet – sofern nicht ausgeschlossen – in der Recorder-/History-Datenbank; bei vielen Markern daher 10–30 s wählen oder `geo_location` in der Recorder-Konfiguration ausschließen.

## Karte und Dashboard

Einfaches Kartenbeispiel:

```yaml
type: map
title: Züge an der Brücke
geo_location_sources:
  - railradar
default_zoom: 12
hours_to_show: 0
theme_mode: auto
```

`geo_location_sources: [railradar]` blendet automatisch den festen Punktmarker und alle aktuellen Zugmarker dieser Integration ein – auch neu hinzugekommene –, ohne andere Geräte-Tracker auf der Karte zu zeigen. Alternativ in der Karten-UI unter **Geolocation sources → Source → RailRadar** auswählen. Die Zugmarker werden automatisch hinzugefügt und entfernt; der Punktmarker bleibt, solange der Eintrag geladen ist. Ein Markdown-Beispiel für die nächsten Züge:

```yaml
type: markdown
title: Nächste Züge
content: |
  {% set s = 'sensor.test_bridge_upcoming_trains' %}
  **{{ states(s) }} Züge in den nächsten {{ state_attr(s, 'horizon_minutes') }} Minuten**
  {% for t in state_attr(s, 'trains') or [] %}
  - **{{ t.line }}** · {{ t.origin }} → {{ t.destination }}
    · {{ as_timestamp(t.estimated) | timestamp_custom('%H:%M') }}
    {% if t.delay_seconds > 0 %}· +{{ (t.delay_seconds / 60) | round(0, 'ceil') | int }} min{% endif %}
    {% if not t.realtime %}· Fahrplan{% endif %}
  {% endfor %}
  {% set recent = state_attr(s, 'recently_passed') or [] %}
  {% if recent %}
  **Gerade durchgefahren**
  {% for t in recent | reverse %}
  - {{ t.line }} · {{ t.origin }} → {{ t.destination }} · {{ as_timestamp(t.estimated) | timestamp_custom('%H:%M') }}
  {% endfor %}
  {% endif %}
```

## Aktionen

### `railradar.get_passages`

Liefert die nächsten Züge als Antwort, z. B. für Skripte oder Sprachassistenten.

```yaml
action: railradar.get_passages
data:
  config_entry_id: 01MAW8A5BQRZ83M1ZMTFDRZ46W
  limit: 5
response_variable: passages
```

Antwort:

```json
{
  "config_entry_id": "…",
  "name": "Brücke Hauptstraße",
  "updated_at": "2026-12-27T07:10:00+00:00",
  "total_upcoming": 7,
  "realtime": true,
  "trains": [ { "line": "RE1", "estimated": "…", "delay_seconds": 100 } ]
}
```

### `railradar.refresh`

Erzwingt sofort eine Aktualisierung. Ohne `config_entry_id` werden alle geladenen RailRadar-Punkte aktualisiert.

```yaml
action: railradar.refresh
data:
  config_entry_id: 01MAW8A5BQRZ83M1ZMTFDRZ46W
```

## Automationen

Blueprint: [`blueprints/automation/railradar/train_approaching.yaml`](blueprints/automation/railradar/train_approaching.yaml) – benachrichtigt, sobald `binary_sensor.<punkt>_train_approaching` auf `on` geht.

Eigene Automation mit dem Event:

```yaml
triggers:
  - trigger: state
    entity_id: event.test_bridge_train_passage
    not_to: ["unknown", "unavailable"]
actions:
  - action: notify.persistent_notification
    data:
      title: "Zug durchgefahren"
      message: "{{ state_attr('event.test_bridge_train_passage', 'line') }} nach {{ state_attr('event.test_bridge_train_passage', 'destination') }}"
mode: single
```

## Wie „live“ ist live?

Öffentliche Bahndaten enthalten für alle Züge flächendeckend **keine GPS-Positionen**. RailRadar berechnet deshalb:

1. die planmäßige Vorbeifahrtzeit aus Streckengeometrie (`shapes.txt`) und den umliegenden Halten,
2. die Verspätung an der Brücke aus den Echtzeit-Updates der umliegenden Halte,
3. die Kartenposition aus aktueller Uhrzeit, Verspätungen und Streckengeometrie zwischen den Halten.

Die Position ist daher eine Interpolation entlang der richtigen Strecke – an Bahnhöfen und zwischen Halten plausibel, aber kein exaktes Radarbild. Züge ohne Echtzeitdaten werden mit `realtime: false` und `data_source: schedule` gekennzeichnet. Als „live“ im engeren Sinn gilt der GTFS-RT-Feed, der laut gtfs.de alle 10 Sekunden aktualisiert wird.

## Datenvolumen und Aktualisierung

- **Fahrplan:** ca. 220 MB Download (113 MB + 109 MB) und etwa 100–150 s Indexaufbau auf einem kräftigen Rechner; standardmäßig alle 7 Tage. Die ZIP-Dateien werden mit ETag/`If-None-Match` geprüft.
- **Echtzeit:** Der freie Deutschland-Feed ist ca. 10,5 MB groß (gzip ca. 3,8 MB) und wird standardmäßig alle 60 s geladen – das sind rund 225 MB/Stunde bzw. einige Gigabyte pro Tag, solange Home Assistant läuft. Wer das reduzieren möchte:
  - Intervall auf 120–300 s erhöhen,
  - oder später den optionalen DB-OpenBoards-Modus nutzen (deutlich kleiner, siehe Backlog).
- Nach einem Neustart wird der vorhandene Index sofort verwendet; Echtzeitdaten werden beim ersten Refresh geladen.

## Bekannte Grenzen

- **Güterzüge:** Es gibt keine öffentliche deutschlandweite Fahrplan- oder Echtzeitquelle. RailRadar zeigt ausschließlich Fahrplan-Züge (Personenverkehr, ggf. im Fahrplan enthaltene Sonderzüge). Güterzüge sind als Backlog vermerkt; eine spätere lokale Erkennung am Punkt könnte „ein Zug ist vorbeigefahren“ melden, aber weder Vorwarnung noch Typzuordnung garantieren.
- **Tram/U-Bahn:** nicht enthalten. Tram wäre nur mit einem zusätzlichen ÖPNV-Datensatz (deutschlandweit 1,3 GB) sinnvoll und ist optional für später vorgemerkt; U-Bahn ist nicht vorgesehen.
- **Echtzeitabdeckung:** Der freie gtfs.de-Stream enthält Echtzeitdaten nur für die dort gelisteten Verbünde/Unternehmen. Andere Züge erscheinen pünktlich nach Fahrplan mit `realtime: false`.
- **Fahrplanaktualität:** Kurzfristige Fahrplanänderungen werden erst mit der nächsten Fahrplan-Aktualisierung (Standard 7 Tage) übernommen. Der Vorschauzeitraum des Feeds beträgt 30 Tage.
- **Kartenmarker:** Der feste Punktmarker ist immer sichtbar; Zugmarker nur für Züge, die den Punkt in den nächsten Minuten passieren und sich im Kartenradius befinden. Es werden nicht alle Züge Deutschlands gleichzeitig angezeigt.
- **Interpolation:** Bei Umleitungen, Ersatzverkehren oder fehlerhaften Shapes kann die Position oder Vorbeifahrtzeit abweichen. Ausfälle werden nur erkannt, wenn der GTFS-RT-Feed sie meldet.
- **DB OpenBoards:** Die Anbindung ist implementiert, konnte aber noch nicht mit echten Zugangsdaten getestet werden, weil der DB API Marketplace zum Entwicklungszeitpunkt im Wartungsmodus war. Die Zuordnung nutzt Linienname + Planzeit (±4 min) an den Nachbarhalten. Halte ohne EVA-Zuordnung im OpenStation-Verzeichnis (z. B. manche S-Bahn-Endpunkte mit abweichendem Namen) werden nicht abgefragt; im Hybrid-Modus übernimmt für diese Züge GTFS-RT. Einzelne OpenBoards-Ausfälle werden nur dann als Gesamtausfahrt gewertet, wenn beide Ankerhalte ausgefallen sind.
- **DB-OpenBoards-Kontingent:** Free-Tarif mit 10 Anfragen/s; bei sehr dicht befahrenen Punkten mit vielen Anschlussbahnhöfen kann eine Aktualisierung mehrere Sekunden dauern (maximal 60 Bahnhöfe, 5 parallel).

## Deinstallation

1. **Einstellungen → Geräte & Dienste → RailRadar** öffnen und den bzw. die Punkte löschen. Dabei werden Gerät, Entitäten, Reparaturhinweise und der zwischengespeicherte Index (`config/railradar/index_<entry_id>.sqlite`) entfernt.
2. Integration über das Drei-Punkte-Menü entfernen (bei manueller Installation) bzw. im **Home Assistant Marketplace** deinstallieren.
3. Optional den Ordner `config/railradar` löschen – er enthält zusätzlich die Fahrplan-ZIPs (ca. 220 MB) für eine schnellere Neueinrichtung.

## Fehlerbehebung

| Problem | Ursache / Lösung |
|---|---|
| `No trains found at …` (Reparaturhinweis) | Koordinate/Radius prüfen. Liegt der Punkt nicht auf einer Strecke, erscheint der Hinweis. Beim ersten Start ggf. warten, bis der Index fertig ist. |
| Sensor `unknown`, Status `schedule_only` | Echtzeitquelle nicht erreichbar oder veraltet; Datenstatus-Attribute `realtime_error` prüfen. Die Fahrplananzeige bleibt verfügbar. |
| Keine Kartenmarker | Kartenradius > 0? Züge müssen bereits fahren (nicht vor Abfahrt) und innerhalb des Radius sein. Der feste Punktmarker (`marker_type: point`) ist unabhängig davon sichtbar, solange der Eintrag geladen ist. |
| Ersteinrichtung dauert lange | Normal: zwei Fahrplandateien werden geladen und indexiert. Logs unter **Einstellungen → System → Protokolle** nach „RailRadar“ durchsuchen. |
| Index veraltet | Option „Fahrplan aktualisieren“ verringern oder Eintrag neu laden. |

Diagnosedaten: **Einstellungen → Geräte & Dienste → RailRadar → Diagnose herunterladen**. Enthalten Einstellungen, Indexinfo und die nächsten Züge, aber keine Zugangsdaten (es werden keine gespeichert).

## Qualitätsmaßstab

Die Integration orientiert sich vollständig am [Home-Assistant-Quality-Scale](https://www.home-assistant.io/docs/quality_scale/) (Bronze, Silver, Gold, Platinum). Eine Custom-Integration trägt in Home Assistant immer das Label **Custom**; die offizielle Stufe gibt es nur für Integrationen im Core. Die Umsetzung und die Abweichungen sind in [`docs/quality_scale.md`](docs/quality_scale.md) dokumentiert.

## Entwicklung und Tests

```bash
python3 -m venv .venv
.venv/bin/pip install pytest-homeassistant-custom-component==0.13.316 pytest-cov \
  gtfs-realtime-bindings==3.0.0 mypy ruff
.venv/bin/pytest -q --cov=custom_components.railradar --cov-report=term-missing
.venv/bin/mypy
.venv/bin/ruff check custom_components tests scripts
```

Aktueller Stand: 115 Tests, 98 % Abdeckung, mypy strict und ruff ohne Befunde. Die Tests verwenden synthetische GTFS-, GTFS-RT-, OpenBoards- und OpenStation-Daten (kein Netzwerk nötig). Details zur Mitarbeit stehen in [`CONTRIBUTING.md`](CONTRIBUTING.md), die CI-Ausführung in [`.github/workflows/ci.yml`](.github/workflows/ci.yml). Manueller Test mit echten Daten:

```bash
python scripts/live_probe.py --lat 48.1416 --lon 11.5360 --radius 150
```

## Projektstruktur

```
custom_components/railradar/   Integration
  gtfs_static.py               Fahrplan-Download-Index (SQLite)
  gtfs_rt.py                   GTFS-RT-Parsing und Verspätungsinterpolation
  openboards.py                DB-OpenBoards-Client, Bahnhofsplanung, Abgleich
  openstation.py               OpenStation-NeTEx-Parser und Bahnhofsverzeichnis
  passages.py                  Vorbeifahrten und Kartenpositionen
  coordinator.py               DataUpdateCoordinator
  feed_manager.py              ZIP-Download, ETag, Indexverwaltung
  sensor.py / binary_sensor.py / event.py / geo_location.py
tests/                         Pytest-Suite mit synthetischen Feeds und HA-Harness
blueprints/                    Benachrichtigungs-Blueprint
docs/                          Architektur, Datenquellen, Entwicklung, Quality Scale, Dashboard
.github/workflows/ci.yml       CI: Tests, Coverage, mypy, ruff
CHANGELOG.md                   Versionshistorie
hacs.json                      Marketplace-Metadaten (historischer Dateiname)
```

## Lizenz

MIT für den Code. Die Daten unterliegen den oben genannten Lizenzen (CC BY 4.0, ODbL 1.0, CC BY-SA 4.0).
