# Herald

Kündigt neue Filme, Serienfolgen und Alben aus Plex an – in **Discord**, **Telegram** und **ntfy**.
Die Ankündigungsfunktion von Tautulli, ohne den Rest: keine Statistiken, keine Watch-History, nur „ist neu → wird gepostet“.

- Bibliotheken einzeln auswählbar
- Serien unterscheidet Herald nach **neuer Serie**, **neuer Staffel** und **neuen Folgen** (oder alles als Folge)
- mehrere neue Folgen einer Staffel kommen in eine Nachricht (`S02E03–E06`)
- Vorlagen pro Typ, wahlweise **HTML**, über 80 Platzhalter, Live-Vorschau ohne Senden
- Poster als Bild, Links zu IMDb, TMDB, TVDB, Trakt, Letterboxd, MusicBrainz und Plex Web
- **Lücken**: zeigt je Serie und Staffel, welche Folgen laut TheTVDB fehlen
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

## Serie, Staffel oder Folge?

Im Modus *Neue Serie / Neue Staffel / Neue Folge(n)* (Standard) gilt für neue Folgen einer Staffel:

| Fall | Ankündigung |
|---|---|
| Alle Folgen der Serie sind neu (seit Aktivieren der Bibliothek) | **Neue Serie** |
| Alle Folgen dieser Staffel sind neu | **Neue Staffel** |
| sonst | **Neue Folge(n)**, mehrere als eine Nachricht |

Folgen, die innerhalb von 24 Stunden nach einer „Neue Serie“- oder „Neue Staffel“-Ankündigung nachrutschen,
werden nicht noch einmal einzeln gepostet. Im Modus *Immer als Folge(n)* gibt es nur Folgen-Ankündigungen.

## Vorlagen

Eine Vorlage pro Typ (Film, Neue Serie, Neue Staffel, Neue Folge(n), Album). Die erste Zeile wird bei
Discord und ntfy zum Titel.

- **HTML an:** erlaubt sind `<b> <i> <u> <s> <a href> <code> <pre> <blockquote> <tg-spoiler>`, Zeilenumbrüche
  wie getippt. Telegram bekommt HTML, Discord und ntfy automatisch Markdown.
- **HTML aus:** reiner Text, die erste Zeile wird fett.
- Eine Zeile, deren Platzhalter **alle leer** sind, fällt weg – `⭐ Bewertung: <b>{rating}/10</b>` erscheint nur,
  wenn es eine Bewertung gibt. Leere `()` und doppelte `·` verschwinden ebenfalls.
- Die Vorschau rendert live mit einem zufälligen passenden Eintrag aus Plex (🎲 würfelt neu) – ohne zu senden.
  Gibt es nichts Passendes, nimmt sie erfundene Beispieldaten. „Vorschau senden“ schickt sie an alle aktiven Ziele.

Die vollständige Liste der Platzhalter mit Beschreibung und Beispielwerten steht in der WebGUI unter
*Vorlagen → Alle Platzhalter*. Die wichtigsten:

| Typ | Platzhalter |
|---|---|
| Film | `{title} {year} {summary} {genres} {rating} {duration} {duration_hm} {video_resolution} {video_dynamic_range} {audio_languages} {imdb_url} {tmdb_url}` |
| Neue Serie | `{show_name} {year} {summary} {genres} {rating} {season_count} {show_episode_count} {network} {thetvdb_url}` |
| Neue Staffel | `{show_name} {season_num00} {season_name} {season_episode_count} {summary} {genres} {rating} {thetvdb_url}` |
| Neue Folge(n) | `{show_name} {se} {season_num00} {episode_num00} {episode_name} {episode_range} {episode_count} {duration} {air_date}` |
| Album | `{artist_name} {album_name} {year} {track_count} {genres} {record_label} {musicbrainz_url}` |

## Manuell prüfen

*Übersicht → Manuell*: Bibliotheken anhaken (oder *Alle*), dann

- **Jetzt prüfen** – sofort nach Neuem suchen, optional vorher einen Plex-Scan auslösen,
- **Neuesten Eintrag testweise senden** – schickt je Bibliothek den neuesten Eintrag, ohne ihn als angekündigt
  zu markieren.

## Lücken

Der Tab *Lücken* vergleicht Serien aus Plex mit der Folgenliste von [TheTVDB](https://thetvdb.com) (Ausstrahlungsreihenfolge).
Die Suche liest nur. Nötig ist ein API-Key (v4) unter *Einstellungen → TheTVDB*. Die volle Suche startet auf Knopfdruck oder einmal am Tag (siehe unten).

- Entscheidend ist der **Folgenname im Dateinamen** (`Serie - S13E05 - Titel.mkv`), verglichen mit dem deutschen,
  dem originalen und dem englischen Titel. Nummer und Plex-Zuordnung helfen, wenn der Name fehlt oder mehrfach vorkommt.
- Weichen die Nummern laufend von TheTVDB ab, zählt nur noch der Name.
- **unsicher** statt *fehlt* heißt eine Folge, wenn sich Name, Nummer und Plex widersprechen oder der Titel nur ähnlich ist.
  Der Grund steht dabei.
- Nicht ausgestrahlte Folgen und solche ohne Datum gelten nicht als fehlend. Specials sind abschaltbar (Standard: aus).
- Ein Zusatz wie „(2)“ oder „Teil 2“, den nur eine Seite trägt, stört nicht, solange die Nummer passt.
- Bevor eine Folge „fehlt“ heißt, sieht Herald über Plex im Serienordner nach. Liegt die Datei dort, steht sie als
  **Datei da** in der Liste, mit dem Grund (nicht eingelesen oder unter welcher anderen Serie).
- Steckt eine Doppelfolge in einer Datei, die nur die erste nennt, erkennt Herald das an der Laufzeit: Bei zwei Teilen
  derselben Geschichte („Pilotfilm (1)“, „Pilotfilm (2)“) gelten beide als vorhanden, sonst ist die zweite „unsicher“.
- Datei korrigiert? *Neu prüfen* an der Serie lässt Plex ihren Ordner scannen und prüft nur diese Serie. Ist alles da,
  verschwindet sie aus der Liste. *Passt so* zählt eine unsichere Folge dauerhaft als vorhanden.
- Kommen in Plex Folgen dazu oder verschwinden welche, prüft Herald die Serie nach fünf bis zehn Minuten von selbst neu.
  Neue Serien nimmt erst die nächste volle Suche auf.
- Das Ergebnis ist nach Bibliothek gruppiert (bei mehreren Ordnern je Ordner), jede Gruppe hat ihre eigene Sortierung.
- Serien und Staffeln lassen sich ausblenden. Folgenlisten werden 24 Stunden zwischengespeichert.
- Serien, zu denen Plex keine TheTVDB-ID kennt, stehen unter *Nicht prüfbar*.

### Fehlende Folgen über Sonarr suchen

Optional: unter *Einstellungen → Sonarr* URL und API-Key eintragen, *Verbinden*, speichern.
Danach hat jede fehlende Folge einen Knopf *Suchen*, jede Staffel einen für alle fehlenden Folgen.

- Mit **Lücken automatisch an Sonarr melden** geht das von selbst: Herald prüft einmal am Tag alles und meldet, was sicher
  fehlt. Neuestes zuerst, höchstens 50 Folgen am Tag (einstellbar). Standard ist aus.
  Jede Folge kostet in der Regel Anfragen bei jedem Indexer; hat ein Indexer ein Tageslimit, den Wert senken.
  Hat Sonarr alle Indexer nach Fehlern gesperrt, wartet Herald.
- Nur Folgen, die als **fehlt** dastehen, gehen an Sonarr, nie *unsicher*, *Datei da* oder Ausgeblendetes. Zugeordnet wird über die
  TheTVDB-Folgen-ID, abweichende Nummern in deinen Dateien spielen keine Rolle.
- Kennt Sonarr die Serie nicht, legt Herald sie an, ohne sonst etwas zu überwachen. Überwacht werden nur die gesuchten Folgen:
  Taucht eine erst später auf, lädt Sonarr sie dann. Ist sie geladen oder auf anderem Weg in Plex angekommen, schaltet Herald
  die Überwachung wieder ab.
- Heißt ein Release anders als die Serie in Sonarr, erkennt Sonarr sie nur an der TheTVDB-ID und importiert nicht selbst. Hat
  Herald die Folge beauftragt und erkennt Sonarr in der Datei genau diese Folge, stößt Herald den Import innerhalb von etwa fünf Minuten an.
- Als Ordner einen **Zwischenordner** nehmen, nicht die Plex-Bibliothek. Mit *Automatisch* nimmt Herald den Root Folder, der wie
  die Plex-Bibliothek heißt, sonst `Serien`, sonst den einzigen.
- Führt Sonarr die Serie schon woanders, meldet die Automatik sie nicht und zeigt den Grund. Der Knopf *Suchen* warnt nur.
- Ohne aktiven Indexer und Downloader in Sonarr meldet Herald nichts und zeigt den Grund. Sonst stünden Folgen als *gesucht* da,
  ohne dass je etwas käme.
- Wurde nach drei Tagen nichts gefunden, lässt die Automatik noch einmal suchen (zählt zum Tageslimit).
- **Es kommt nichts an?** *Sonarr prüfen* geht den Weg Schritt für Schritt durch: erreichbar, Key, Indexer, Downloader, Ordner.
  *Warum?* an einer Folge prüft zusätzlich die Serie und Folge in Sonarr und macht eine Probesuche, ohne etwas zu laden.
- Holt ein anderes Programm die Datei aus dem Zwischenordner, merkt Sonarr das erst beim nächsten Scan. Herald lässt Sonarr bei
  geladenen Folgen deshalb alle fünf Minuten nachsehen, dazu bei *Neu prüfen*, *Suchen* und *Warum?*. Danach steht dort *geladen, abgeholt*, und *Suchen* lädt die Folge bei Bedarf neu.
- Ist ein Zwischenordner (Root Folder) ganz leer, bricht Sonarr den Scan ab und führt abgeholte Dateien weiter. Deshalb in jeden
  einmal eine kleine Datei legen, zum Beispiel `platzhalter.txt`. Fehlt sie, sagt *Warum?* das.
- Fehlt eine Staffel ganz, sucht Sonarr nach der ganzen Staffel (auch als Paket), sonst Folge für Folge.
- Der Stand (gesucht, lädt, geladen, hängt) steht in der Liste. Umwandeln und Einsortieren macht Herald nicht.

Metadata provided by [TheTVDB](https://thetvdb.com). Please consider adding missing information or subscribing.

## Hinweise

- Der Plex-Zugriff prüft kein TLS-Zertifikat (Plex im LAN hat meist keines, das passt).
- Telegram-Captions sind auf 1024 Zeichen begrenzt; die Beschreibung wird dann gekürzt.
- Löschen von `config/herald.db` setzt alles zurück; danach gilt wieder „ab jetzt“.
