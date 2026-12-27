# RailRadar

Zeigt die nächsten Züge an einem frei wählbaren Punkt in Deutschland (z. B. einer Brücke) und stellt die Züge, die auf dem Weg dorthin sind, live auf der Home-Assistant-Karte dar.

- Nächste Züge mit Linie, Typ, Betreiber, Richtung, Ziel, Verspätung und Datenquelle
- Live-Karte mit interpolierten Positionen (kein GPS) im wählbaren Radius
- Binärsensor „Zug naht“, Event „Zugdurchfahrt“, Blueprint und zwei Aktionen
- Ohne Zugangsdaten: DELFI/gtfs.de-Fahrplan + freier GTFS-RT-Feed
- Optional: DB OpenBoards als Hauptquelle mit GTFS-RT als Lückenfüller (Hybrid, Standard 180 s, einstellbar)

Die Datei `hacs.json` behält ihren historischen Namen; die Integration wird über den **Home Assistant Marketplace** (früher HACS) oder manuell installiert.

Güterzüge, Tram und U-Bahn sind dokumentierte Backlog-Punkte. Details, Architektur und Grenzen stehen in der [README](README.md) und unter [docs/](docs/).
