# RailRadar

Zeigt die nächsten Züge an einem frei wählbaren Punkt in Deutschland (z. B. einer Brücke) und stellt die Züge, die auf dem Weg dorthin sind, live auf der Home-Assistant-Karte dar.

- Nächste 5 Züge mit Linie, Typ, Betreiber, Richtung, Ziel, Verspätung
- Karte mit interpolierten Positionen (kein GPS) im wählbaren Radius
- Binärsensor „Zug naht“, Event „Zugdurchfahrt“, Blueprint
- Offene DELFI-/gtfs.de-Daten, keine Zugangsdaten nötig

Güterzüge, Tram und DB OpenBoards sind dokumentierte Backlog-Punkte. Details und Grenzen stehen in der [README](README.md).
