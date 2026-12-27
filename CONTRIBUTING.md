# Beitragen

Danke für dein Interesse an RailRadar! Fehlerberichte, Verbesserungen an der Dokumentation und Pull Requests sind willkommen.

## Fehler melden

Bitte ein Issue mit folgenden Angaben öffnen:

- RailRadar-Version (Optionen → Status oder `manifest.json`)
- Home Assistant Version und Installationsart (OS/Supervised/Container/Core)
- Live-Modus (`hybrid`, `auto`, `openboards`, `gtfs_rt`) und ob DB-Zugangsdaten gesetzt sind (**niemals** Key oder Client-ID mitschicken)
- betroffener Punkt (Koordinaten nur, wenn du sie teilen möchtest), Radius, Zeithorizont
- erwartetes und tatsächliches Verhalten
- relevante Logzeilen (Einstellungen → System → Protokolle, nach `RailRadar` filtern) und ggf. Diagnose-Download (API-Key ist geschwärzt)

Sicherheitslücken bitte **nicht** als öffentliches Issue melden, sondern wie in [SECURITY.md](SECURITY.md) beschrieben.

## Entwicklung

```bash
python3 -m venv .venv
.venv/bin/pip install pytest-homeassistant-custom-component==0.13.316 \
  pytest-cov gtfs-realtime-bindings==3.0.0 mypy ruff
.venv/bin/pytest -q --cov=custom_components.railradar --cov-report=term-missing
.venv/bin/mypy
.venv/bin/ruff check custom_components tests scripts
```

Weitere Hinweise und Debugging-Tipps stehen in [docs/development.md](docs/development.md).

## Pull Requests

- Kleine, fokussierte Commits mit klarer Beschreibung.
- Neue Logik mit Tests abdecken; die Abdeckung pro Modul soll über 95 % bleiben.
- `mypy` (strict) und `ruff` müssen sauber sein.
- Öffentliche Schnittstellen, Entitäten, Optionen und Datenquellen in `README.md`, `docs/` und `CHANGELOG.md` dokumentieren.
- Keine Zugangsdaten, Tokens oder persönlichen Daten in Code, Tests, Logs oder Screenshots.
- Bestehende Entitäts-IDs und Optionsschlüssel möglichst nicht umbenennen; falls doch, Migration und Hinweis im Changelog ergänzen.
- Die Datei `hacs.json` behält ihren historischen Namen, weil der Home Assistant Marketplace sie so erwartet. In Texten heißt das Produkt **Home Assistant Marketplace**.

## Code-Stil

- Python 3.13+-Syntax, vollständige Typannotationen, `from __future__ import annotations`.
- Blockierende Arbeit (Dateien, ZIP, SQLite, Parsing großer Nutzlasten) im Executor; HTTP ausschließlich über `async_get_clientsession(hass)`.
- Öffentliche Funktionen und Module mit Docstrings; nicht offensichtliche Algorithmen kurz kommentieren.
- Keine neuen Laufzeitabhängigkeiten ohne guten Grund; bevorzugt Standardbibliothek und die bereits genutzte `gtfs-realtime-bindings`.

## Datenlizenzen

Mit einem Beitrag bestätigst du, dass du keine Daten oder Texte einfügst, deren Lizenz eine Veröffentlichung unter MIT bzw. den genannten Datenlizenzen (CC BY 4.0, ODbL 1.0, CC BY-SA 4.0, CC0) ausschließt.
