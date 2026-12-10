# Herald

Kündigt neue Filme, Serienfolgen und Alben aus Plex an – in **Discord**, **Telegram** und **ntfy**.
Die Ankündigungsfunktion von Tautulli, ohne den Rest: keine Statistiken, keine Watch-History, nur „ist neu → wird gepostet“.

- Bibliotheken einzeln auswählbar
- Poster als Bild, IMDb/TMDB/TVDB-Links
- mehrere Folgen einer Staffel werden zu einer Nachricht zusammengefasst (`S02E03–E06`)
- Vorlagen je Medientyp mit Platzhaltern
- schlanke WebGUI, Einstellungen in einer JSON-Datei
- Docker (Unraid-Template liegt bei) oder standalone mit Python 3.11+

## Wie es arbeitet

Herald fragt die Plex-API alle *n* Sekunden nach den neuesten Einträgen jeder aktivierten Bibliothek
(sortiert nach `addedAt`). Neu ist, was

1. nach dem Aktivieren der Bibliothek hinzugefügt wurde (beim Aktivieren wird **nichts nachgeholt**),
2. noch nicht angekündigt wurde und
3. älter als die *Wartezeit* ist – damit Plex Titel, Poster und Beschreibung fertig hat.

Gesendet wird an alle aktiven Ziele gleichzeitig. Klappt mindestens eines, ist der Eintrag erledigt.
Scheitern alle, wird es beim nächsten Lauf erneut versucht (max. 3×). Pro Lauf höchstens 25 Nachrichten,
der Rest folgt im nächsten – ein großer Import flutet den Kanal also nicht.

Kein Dateisystem-Scan, keine Plex-Webhooks (die brauchen Plex Pass) – nur die Plex-API.

## Unraid

1. Template nach `/boot/config/plugins/dockerMan/templates-user/my-herald.xml` kopieren
   (oder über *Docker → Add Container → Template* die Datei `unraid/herald.xml` einfügen).
2. Container anlegen, WebUI öffnen: `http://<unraid-ip>:8484`.
3. Plex-URL + Token eintragen → *Verbinden* → Bibliotheken anhaken → Ziel einrichten → *Test* → *Speichern*.

Als Plex-URL im Bridge-Netz die LAN-IP des Servers nehmen, z. B. `http://192.168.1.10:32400`.

## Docker

```bash
docker run -d --name herald -p 8484:8484 -v /pfad/zu/config:/config \
  -e PUID=1000 -e PGID=1000 -e TZ=Europe/Berlin ghcr.io/zer0de-r00tsec/herald:latest
```

oder `docker compose up -d` mit der beiliegenden `docker-compose.yml`.

## Standalone

```bash
git clone https://github.com/zer0de-r00tSec/herald && cd herald
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
CONFIG_DIR=./config .venv/bin/python -m app
```

Als Dienst: `contrib/herald.service` (systemd).

## Umgebungsvariablen

| Variable | Standard | Zweck |
|---|---|---|
| `PORT` | `8484` | Port der WebGUI |
| `CONFIG_DIR` | `/config` bzw. `./config` | Einstellungen (`settings.json`) und Datenbank (`herald.db`) |
| `WEBUI_PASSWORD` | leer | Passwortschutz der WebGUI (HTTP Basic), leer = aus |
| `WEBUI_USER` | `admin` | Benutzername dazu |
| `PUID` / `PGID` | `99` / `100` | Nur Docker: Benutzer, unter dem der Prozess läuft |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` |

Alles andere wird in der WebGUI eingestellt.

## Ziele einrichten

- **Discord:** Kanal → Einstellungen → Integrationen → Webhooks → *Neuer Webhook* → URL kopieren.
- **Telegram:** Bot bei @BotFather anlegen, Bot in die Gruppe/den Kanal holen. Chat-ID z. B. über
  `https://api.telegram.org/bot<TOKEN>/getUpdates` nach einer Nachricht in der Gruppe. Für Themen in
  Foren-Gruppen zusätzlich die Thema-ID.
- **ntfy:** Server (Standard `https://ntfy.sh`) und Topic, Token nur bei geschützten Topics.

## Vorlagen

| Typ | Platzhalter |
|---|---|
| Film | `{title} {year} {summary} {resolution} {duration} {genres} {rating} {studio} {library}` |
| Serie | `{show} {se} {season} {episodes} {episode_title} {count} {summary} {year} {resolution} {library}` |
| Musik | `{artist} {album} {year} {tracks} {genres} {summary} {library}` |

`{se}` ergibt z. B. `S01E05` oder `S01E03–E06`. Leere Werte und leere Klammern verschwinden.

## Hinweise

- Der Plex-Zugriff prüft kein TLS-Zertifikat (Plex im LAN hat meist keines, das passt).
- Telegram-Captions sind auf 1024 Zeichen begrenzt; die Beschreibung wird dann gekürzt.
- Löschen von `config/herald.db` setzt alles zurück; danach gilt wieder „ab jetzt“.
