# Sicherheit

## Unterstützte Versionen

| Version | Unterstützt |
|---|---|
| 0.3.x | ✅ |
| < 0.3 | ❌ |

## Sicherheitslücken melden

Bitte **keine** öffentlichen Issues für Sicherheitslücken erstellen. Nutze stattdessen die privaten Sicherheitsmeldungen von GitHub:

<https://github.com/TheWildBear/railradar/security/advisories/new>

Bitte beschreibe:

- betroffene Version und Betriebsart
- Auswirkungen und Angriffsszenario
- Schritte zur Reproduktion
- ggf. einen Fixvorschlag

Bitte keine echten Zugangsdaten, Tokens oder personenbezogenen Daten mitschicken.

## Sicherheitsmodell

- **Zugangsdaten:** RailRadar benötigt ohne DB OpenBoards keine Zugangsdaten. Optional gespeicherte `DB-Api-Key`-/`DB-Client-Id`-Werte liegen im Konfigurationseintrag (`.storage/core.config_entries`) von Home Assistant, werden als Passwortfeld eingegeben und in der Diagnose als `**REDACTED**` ausgegeben. Sie werden ausschließlich an `apis.deutschebahn.com` gesendet.
- **Netzwerk:** Alle Datenquellen werden per HTTPS abgerufen (`download.gtfs.de`, `realtime.gtfs.de`, `bahnhof.de`, `apis.deutschebahn.com`). Es werden keine Daten an Server des Projektautors gesendet; ein solcher Server existiert nicht.
- **Aktionen:** `railradar.refresh` und `railradar.get_passages` sind reine Lese-/Aktualisierungsaktionen ohne Dateisystem- oder Konfigurationszugriff.
- **Dateien:** Die Integration schreibt ausschließlich unter `config/railradar` (Fahrplan-ZIPs, SQLite-Indizes, OpenStation-Verzeichnis, Metadaten). Downloads und Indexbauten sind atomar; ein Fehler ersetzt keine funktionierende Datei.
- **Ressourcen:** Kartenmarker sind auf 100 pro Punkt begrenzt (Standard 30). Der Index enthält nur den Korridor um den Punkt.
- **Abhängigkeiten:** Laufzeitabhängigkeit ist `gtfs-realtime-bindings==3.0.0` (Protobuf-Parser, kein I/O). Sicherheitsupdates werden über GitHub Actions und Dependabot/Renovate oder manuelle Prüfung nachgezogen.

## Bekannte Einschränkungen

- Die OpenBoards-Anbindung ist optional und noch nicht gegen die echte API getestet (Marketplace-Wartungsmodus). Fehler führen im Hybrid-/Auto-Modus zum Rückfall auf GTFS-RT.
- Die Genauigkeit der Daten hängt von den Upstream-Quellen und der dortigen Abdeckung ab; siehe [docs/data_sources.md](docs/data_sources.md).
