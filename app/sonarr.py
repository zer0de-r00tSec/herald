"""Fehlende Folgen über Sonarr suchen. Zugeordnet wird über die TheTVDB-Folgen-ID, nie über Nummern."""
from __future__ import annotations

import asyncio
import logging
import re
import socket
import time
from collections import Counter
from typing import Callable

import httpx

from .config import SettingsStore
from .db import DB

log = logging.getLogger("herald")

ADD_WAIT = 120  # Sekunden, bis Sonarr die Folgenliste einer neuen Serie geladen haben muss
POLL = 2.0
RESCAN_WAIT = 30  # Sekunden, die Sonarr für den Blick in einen Serienordner bekommt
LIVE = 180  # Sekunden für eine Probesuche über alle Indexer


class SonarrError(Exception):
    pass


class SonarrDown(SonarrError):
    """Betrifft alle Serien: nicht erreichbar, falscher Key, kein passender Ordner."""


def unreachable(e: BaseException) -> str:
    """Woran es liegt, dass keine Verbindung zustande kommt – Container aus und Firewall sehen verschieden aus."""
    if isinstance(e, httpx.ConnectTimeout):
        return "Sonarr antwortet nicht – Firewall/VLAN-Regel, falsche Adresse oder Rechner aus"
    if isinstance(e, httpx.TimeoutException):
        return "Sonarr ist verbunden, antwortet aber zu langsam"
    seen, x = set(), e
    while x is not None and id(x) not in seen:
        seen.add(id(x))
        if isinstance(x, ConnectionRefusedError):
            return "Sonarr-Adresse lehnt ab – läuft der Container, stimmt der Port?"
        if isinstance(x, socket.gaierror):
            return "Sonarr-Adresse unbekannt – Name in der URL prüfen, am besten die IP nehmen"
        x = x.__cause__ or x.__context__
    return f"Sonarr nicht erreichbar: {e.__class__.__name__}"


class Sonarr:
    def __init__(self, url: str, key: str, transport: httpx.AsyncBaseTransport | None = None):
        if not url.strip() or not key.strip():
            raise SonarrDown("Sonarr-URL und API-Key fehlen (Einstellungen)")
        # wie bei Plex: im LAN meist http oder eigenes Zertifikat
        self.client = httpx.AsyncClient(base_url=url.strip().rstrip("/") + "/api/v3", timeout=httpx.Timeout(60, connect=10),
                                        verify=False,
                                        headers={"X-Api-Key": key.strip()}, transport=transport)

    async def __aenter__(self) -> "Sonarr":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.client.aclose()

    async def call(self, method: str, path: str, **kw):
        began = time.monotonic()
        try:
            r = await self.client.request(method, path, **kw)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise SonarrDown(unreachable(e)) from e
        log.debug("Sonarr: %s %s → %d (%d ms)", method, path, r.status_code, 1000 * (time.monotonic() - began))
        if r.status_code in (401, 403):
            raise SonarrDown("Sonarr lehnt den API-Key ab")
        if r.status_code >= 400:
            try:
                d = r.json()
                why = d[0].get("errorMessage") if isinstance(d, list) else d.get("message")
            except (ValueError, LookupError, AttributeError):
                why = ""
            raise SonarrError(f"Sonarr antwortet mit HTTP {r.status_code}" + (f": {why}" if why else ""))
        try:
            return r.json() if r.content else None
        except ValueError as e:
            raise SonarrError("Sonarr liefert kein JSON – stimmt die URL?") from e

    async def options(self) -> dict:
        """Verbindungstest und Auswahl für die Einstellungen."""
        status = await self.call("GET", "/system/status")
        if not isinstance(status, dict) or status.get("appName", "Sonarr") != "Sonarr":
            raise SonarrError("Unter dieser Adresse läuft kein Sonarr")
        roots, profiles = await asyncio.gather(self.call("GET", "/rootfolder"), self.call("GET", "/qualityprofile"))
        return {"version": status.get("version", ""), "roots": [r["path"] for r in roots],
                "profiles": [{"id": p["id"], "name": p["name"]} for p in profiles]}

    async def blockers(self) -> list[str]:
        """Ohne aktiven Indexer und Downloader nimmt Sonarr jede Suche an, findet aber nie etwas."""
        indexers, clients = await asyncio.gather(self.call("GET", "/indexer"), self.call("GET", "/downloadclient"))
        usable = [i for i in indexers if i.get("enableAutomaticSearch") and i.get("supportsSearch", True)]
        ready = {c.get("protocol") for c in clients if c.get("enable")}
        out = []
        if not usable:
            out.append("In Sonarr ist kein Indexer für die automatische Suche aktiv" if indexers
                       else "In Sonarr ist kein Indexer eingerichtet (aus Prowlarr kommt er erst, wenn Sonarr dort unter "
                             "Settings → Apps eingetragen ist)")
        if not ready:
            out.append("In Sonarr ist kein Downloader aktiv" if clients else "In Sonarr ist kein Downloader eingerichtet")
        elif usable and not any(i.get("protocol") in ready for i in usable):
            out.append("Indexer und Downloader in Sonarr passen nicht zusammen (Usenet und Torrent)")
        return out

    async def locked(self) -> str:
        """Sonarr sperrt einen Indexer nach Fehlern (z. B. Anfragelimit) eine Weile. Sind alle gesperrt, verpufft jede Suche."""
        for h in await self.call("GET", "/health"):
            if h.get("type") == "error" and h.get("source") in ("IndexerStatusCheck", "IndexerLongTermStatusCheck"):
                return "Sonarr hat nach Fehlern alle Indexer vorübergehend gesperrt, zum Beispiel weil ein Anfragelimit erreicht ist"
        return ""

    async def watch_series(self, series_id: int) -> None:
        """Mit monitor=none legt Sonarr auch die Serie selbst abgeschaltet an. Spätere Funde lüde es dann nie."""
        await self.call("PUT", "/series/editor", json={"seriesIds": [series_id], "monitored": True})

    async def series(self, tvdb_id: int) -> dict | None:
        rows = await self.call("GET", "/series", params={"tvdbId": tvdb_id})
        return next((s for s in rows if s.get("tvdbId") == tvdb_id), None)

    async def episodes(self, series_id: int) -> list[dict]:
        return await self.call("GET", "/episode", params={"seriesId": series_id})

    async def rescan(self, series_id: int) -> None:
        """Sonarr merkt erst beim nächsten Blick in den Ordner, dass eine Datei abgeholt wurde. Hier sofort nachsehen lassen."""
        cmd = await self.call("POST", "/command", json={"name": "RescanSeries", "seriesId": series_id})
        end = time.monotonic() + RESCAN_WAIT
        while cmd.get("status") in ("queued", "started") and time.monotonic() < end:
            await asyncio.sleep(POLL)
            cmd = await self.call("GET", f"/command/{cmd['id']}")

    async def file_path(self, ep: dict) -> str:
        """Wo Sonarr die Datei einer Folge sieht."""
        rows = await self.call("GET", "/episodefile", params={"seriesId": ep["seriesId"]})
        return next((f.get("path") or "" for f in rows if f.get("id") == ep.get("episodeFileId")), "")

    async def ghost(self, path: str) -> str:
        """Sonarr führt eine Datei, die es nicht mehr gibt? Dann der Grund, sonst leer.
        Ist der Root Folder ganz leer, bricht Sonarr den Scan ab und behält alle alten Einträge."""
        if not path.startswith("/"):
            return ""
        folder, _, name = path.rpartition("/")
        seen = await self.call("GET", "/filesystem", params={"path": folder + "/", "includeFiles": "true"})
        if any(f.get("name") == name for f in seen.get("files") or []):
            return ""
        root = next((r["path"].rstrip("/") for r in await self.call("GET", "/rootfolder") if in_folder(path, r["path"])), "")
        top = await self.call("GET", "/filesystem", params={"path": root + "/", "includeFiles": "true"}) if root else {}
        if root and not top.get("files") and not top.get("directories"):
            return (f"Die Datei ist weg, Sonarr merkt es aber nicht: Der Ordner {root} ist ganz leer, dann bricht Sonarr den Scan "
                    f"zur Sicherheit ab. Einmal eine kleine Datei hineinlegen, zum Beispiel {root}/platzhalter.txt, und liegen "
                    "lassen. Danach „Neu prüfen“")
        return "Die Datei ist weg, Sonarr führt sie aber noch. In Sonarr bei der Serie „Refresh & Scan“ drücken"

    async def add(self, tvdb_id: int, root: str, profile: int) -> dict:
        """Serie anlegen, ohne dass Sonarr von sich aus etwas überwacht oder lädt."""
        found = await self.call("GET", "/series/lookup", params={"term": f"tvdb:{tvdb_id}"})
        s = next((x for x in found if x.get("tvdbId") == tvdb_id), None)
        if not s:
            raise SonarrError("Sonarr findet die Serie bei TheTVDB nicht")
        anime = any(str(g).lower() == "anime" for g in s.get("genres") or [])
        for season in s.get("seasons") or []:
            season["monitored"] = False
        s.update(rootFolderPath=root, qualityProfileId=profile, monitored=True, seasonFolder=True,
                 monitorNewItems="none", seriesType="anime" if anime else s.get("seriesType") or "standard",
                 addOptions={"monitor": "none", "searchForMissingEpisodes": False,
                             "searchForCutoffUnmetEpisodes": False})
        s.pop("id", None)
        s.pop("path", None)
        new = await self.call("POST", "/series", json=s)
        # Sonarr lädt die Folgen im Hintergrund und setzt danach die Überwachung – erst dann weitermachen
        end = time.monotonic() + ADD_WAIT
        while time.monotonic() < end:
            await asyncio.sleep(POLL)
            busy = any(c.get("name") == "RefreshSeries" and c.get("status") in ("queued", "started")
                       for c in await self.call("GET", "/command"))
            if not busy and await self.episodes(new["id"]):
                return new
        raise SonarrError("Sonarr hat die Serie angelegt, lädt aber noch ihre Folgen – gleich noch einmal versuchen")

    async def queue(self) -> dict[int, dict]:
        """Laufende Downloads, Schlüssel ist die Sonarr-Folgen-ID."""
        rows = await self.call("GET", "/queue/details", params={"includeEpisode": "false"})
        return {q["episodeId"]: q for q in rows if q.get("episodeId")}


def only_by_id(q: dict) -> bool:
    """Fertig geladen, aber Sonarr hält den Import an, weil es die Serie nur an der TheTVDB-ID erkannt hat."""
    msgs = " ".join(m for s in q.get("statusMessages") or [] for m in s.get("messages") or [])
    return (q.get("status") == "completed" and q.get("trackedDownloadState") == "importBlocked"
            and "matched to series by ID" in msgs)


def in_folder(path: str, root: str) -> bool:
    root = root.rstrip("/\\")
    return path.startswith((root + "/", root + "\\"))


def choose_root(roots: list[str], fixed: str, library: str) -> str:
    """Eingestellter Ordner, sonst der mit dem Namen der Plex-Bibliothek (…/Dokus), sonst „Serien“, sonst der einzige."""
    if fixed:
        return fixed
    last = {re.split(r"[\\/]", r.rstrip("/\\"))[-1].casefold(): r for r in roots}
    hit = last.get(library.casefold()) or last.get("serien") or (roots[0] if len(roots) == 1 else "")
    if not hit:
        raise SonarrDown("Kein eindeutiger Ordner in Sonarr, bitte unter Einstellungen → Sonarr wählen"
                         if roots else "In Sonarr ist noch kein Root Folder angelegt")
    return hit


def wanted_of(result: dict, show_key: str, ids: list[int]) -> tuple[dict, list[int], set[int]]:
    """Nur was im letzten Ergebnis als „fehlt“ steht, darf zu Sonarr. Dazu die Staffeln, die ganz fehlen."""
    show = next((r for r in result["shows"] if r["key"] == show_key), None)
    if not show or not show.get("tvdb_id"):
        raise SonarrError("Serie steht nicht im letzten Ergebnis – bitte neu nach Lücken suchen")
    asked = set(ids)
    ok, whole = [], set()
    for s in show["seasons"]:
        miss = {e["id"] for e in s["missing"]}
        ok += sorted(miss & asked)
        if len(miss) > 1 and len(miss) == s["total"] and miss <= asked:
            whole.add(s["season"])
    if not ok:
        raise SonarrError("Keine dieser Folgen steht noch als „fehlt“ in der Liste")
    return show, ok, whole


class Fetcher:
    def __init__(self, store: SettingsStore, db: DB, transport: httpx.AsyncBaseTransport | None = None):
        self.store, self.db, self.transport = store, db, transport
        self._adopted: dict[str, dict] = {}  # Download -> Versuche, Zeit und Grund, falls der Import nicht geht
        self.lock = asyncio.Lock()  # zwei Klicks dürfen dieselbe Serie nicht doppelt anlegen

    def client(self) -> Sonarr:
        c = self.store.get()["sonarr"]
        return Sonarr(c["url"], c["key"], self.transport)

    async def search(self, result: dict, show_key: str, ids: list[int], auto: bool = False) -> str:
        show, ids, whole = wanted_of(result, show_key, ids)
        cfg = self.store.get()["sonarr"]
        notes = []
        async with self.lock, self.client() as sonarr:
            tvdb = int(show["tvdb_id"])
            opts = await sonarr.options()
            if why := await sonarr.blockers():  # sonst stünde die Folge als „gesucht“ da und nichts käme
                raise SonarrDown(". ".join(why))
            if locked := await sonarr.locked():
                raise SonarrDown(locked)
            root = choose_root(opts["roots"], cfg["root"], show.get("library") or "")
            profile = cfg["profile"] or next((p["id"] for p in opts["profiles"]), 0)
            series = await sonarr.series(tvdb)
            created = not series
            if created:
                log.info("Sonarr: lege %s an (Ordner %s)", show["title"], root)
                series = await sonarr.add(tvdb, root, profile)
            elif not in_folder(series.get("path") or "", root):
                if auto:  # sonst landete die Folge unbemerkt am Eingang vorbei
                    raise SonarrError(f"{show['title']} nicht gemeldet: Sonarr führt die Serie unter {series.get('path')}, "
                                      f"erwartet wird {root}. Pfad in Sonarr ändern.")
                notes.append(f"Achtung: Sonarr führt die Serie schon unter {series.get('path')}, dort landen die Folgen.")
            episodes = await sonarr.episodes(series["id"])
            if any(e.get("hasFile") and e.get("tvdbId") in ids for e in episodes):  # vielleicht längst abgeholt
                await sonarr.rescan(series["id"])
                episodes = await sonarr.episodes(series["id"])
            known = {e["tvdbId"]: e for e in episodes if e.get("tvdbId")}
            queue = await sonarr.queue()
            hits = [known[i] for i in ids if i in known]
            todo = [e for e in hits if not e.get("hasFile") and e["id"] not in queue]
            if n := len(ids) - len(hits):
                notes.append(f"{n} kennt Sonarr nicht.")
            if n := sum(bool(e.get("hasFile")) for e in hits):
                where = await sonarr.file_path(next(e for e in hits if e.get("hasFile")))
                if why := await sonarr.ghost(where):
                    raise SonarrError(why)
                notes.append(f"{n} hat Sonarr schon als Datei" + (f", zum Beispiel {where}." if where else "."))
            if n := sum(e["id"] in queue and not e.get("hasFile") for e in hits):
                notes.append(f"{n} lädt bereits.")
            for e in hits:
                log.debug("Sonarr: %s S%02dE%02d (TheTVDB %s) ist Sonarr-Folge %s, überwacht %s, Datei %s, in der Warteschlange %s",
                          show["title"], e["seasonNumber"], e.get("episodeNumber") or 0, e["tvdbId"], e["id"],
                          *("ja" if x else "nein" for x in (e.get("monitored"), e.get("hasFile"), e["id"] in queue)))
            if todo:
                # überwacht: Findet die Suche jetzt nichts, greift Sonarr später von selbst zu
                await sonarr.call("PUT", "/episode/monitor",
                                  json={"episodeIds": [e["id"] for e in todo], "monitored": True})
                # Eine von Hand abgeschaltete Serie mit eigenen Folgen bleibt aus, sonst lüde Sonarr auch die
                if created or not (series.get("monitored", True) or any(e.get("monitored") for e in episodes)):
                    await sonarr.watch_series(series["id"])
                single = []
                for num in sorted({e["seasonNumber"] for e in todo}):
                    eps = [e for e in todo if e["seasonNumber"] == num]
                    clean = not any(e.get("hasFile") or e["id"] in queue
                                    for e in known.values() if e["seasonNumber"] == num)
                    if num in whole and clean:  # ganze Staffel: Staffelpakete erlaubt
                        await sonarr.call("POST", "/command", json={"name": "SeasonSearch", "seriesId": series["id"],
                                                                    "seasonNumber": num})
                    else:
                        single += [e["id"] for e in eps]
                if single:
                    await sonarr.call("POST", "/command", json={"name": "EpisodeSearch", "episodeIds": single})
            self.db.fetch_add([(e["tvdbId"], show_key, e["id"]) for e in todo])
        head = f"Sonarr sucht {len(todo)} Folge(n) von {show['title']}." if todo else "Nichts zu suchen."
        msg = " ".join([head, *notes])
        log.info("Sonarr: %s", msg)
        return msg

    async def check(self, result: dict, show_key: str = "", episode: int = 0) -> list[dict]:
        """Den Weg zu Sonarr Schritt für Schritt prüfen, mit `episode` bis zur Probesuche. Lädt nichts, meldet nichts."""
        steps: list[dict] = []

        def step(ok: bool | None, text: str) -> None:
            steps.append({"ok": ok, "text": text})
            log.info("Sonarr-Prüfung: %s %s", {True: "ok –", False: "FEHLER –", None: "Hinweis –"}[ok], text)

        try:
            await self._check(step, result, show_key, episode)
        except SonarrError as e:
            step(False, str(e))
        return steps

    async def _check(self, step: Callable[[bool | None, str], None], result: dict, show_key: str, episode: int) -> None:
        cfg = self.store.get()["sonarr"]
        async with self.client() as sonarr:
            opts = await sonarr.options()
            step(True, f"Sonarr {opts['version']} antwortet, der API-Key stimmt")
            why = await sonarr.blockers()
            for w in why:
                step(False, w)
            if not why:
                step(True, "Indexer und Downloader sind aktiv")
            for h in await sonarr.call("GET", "/health"):
                step(False if h.get("type") == "error" else None, f"Sonarr meldet: {h.get('message', '')}")
            show = next((r for r in result["shows"] if r["key"] == show_key), None)
            root = ""
            try:
                root = choose_root(opts["roots"], cfg["root"], (show or {}).get("library") or "Serien")
                bad = next((r for r in await sonarr.call("GET", "/rootfolder") if r["path"] == root), None)
                if not bad:
                    step(False, f"Den Ordner {root} gibt es in Sonarr nicht mehr")
                else:
                    step(bool(bad.get("accessible", True)), f"Ordner {root}"
                         + ("" if bad.get("accessible", True) else " ist für Sonarr nicht erreichbar"))
            except SonarrDown as e:
                step(None if len(opts["roots"]) > 1 and not show else False, str(e))
            if cfg["auto"]:
                now = time.time()
                n = sum(now - r["ts"] < 86400 for r in self.db.fetch_all())
                limit = f" von höchstens {cfg['per_day']}" if cfg["per_day"] else ""
                full = bool(cfg["per_day"]) and n >= cfg["per_day"]
                step(None if full else True, f"Automatisch melden ist an, {n}{limit} Folgen in den letzten 24 Stunden gemeldet")
            else:
                step(None, "Automatisch melden ist aus, es geht nur raus, was du mit „Suchen“ anstößt")
            if show and episode:
                await self._check_episode(step, sonarr, show, episode, root)

    async def _check_episode(self, step: Callable[[bool | None, str], None], sonarr: Sonarr, show: dict, episode: int,
                             root: str) -> None:
        order = next((r for r in self.db.fetch_all() if r["episode"] == episode), None)
        step(True if order else None, "Gemeldet am " + time.strftime("%d.%m. um %H:%M", time.localtime(order["ts"]))
             if order else "Diese Folge hat Herald noch nicht an Sonarr gemeldet")
        series = await sonarr.series(int(show["tvdb_id"])) if show.get("tvdb_id") else None
        if not series:
            step(None, f"{show['title']} ist in Sonarr noch nicht angelegt, das macht Herald beim Melden")
            return
        inside = not root or in_folder(series.get("path") or "", root)
        on = bool(series.get("monitored"))  # vor dem Melden aus ist normal, Herald schaltet dann ein
        step(False if not inside or (order and not on) else on or None,
             f"{show['title']} liegt in Sonarr unter {series.get('path')}, überwacht: {'ja' if on else 'nein'}"
             + ("" if inside else f". Erwartet wird {root}, so meldet die Automatik die Serie nicht"))
        async def find() -> dict | None:
            return next((e for e in await sonarr.episodes(series["id"]) if e.get("tvdbId") == episode), None)

        ep = await find()
        had = bool(ep and ep.get("hasFile"))
        if had:
            await sonarr.rescan(series["id"])
            ep = await find()
        if not ep:
            step(False, "Sonarr kennt diese Folge nicht (andere TheTVDB-ID). In Sonarr bei der Serie „Refresh & Scan“ drücken")
            return
        name = f"S{ep['seasonNumber']:02d}E{ep.get('episodeNumber') or 0:02d}"
        if ep.get("hasFile"):
            path = await sonarr.file_path(ep)
            if why := await sonarr.ghost(path):
                step(False, f"{name}: {why}")
            else:
                step(None, f"{name} ist geladen, die Datei liegt noch bei Sonarr und wurde nicht abgeholt: "
                     + (path or series.get("path") or "?"))
            return
        q = (await sonarr.queue()).get(ep["id"])
        if (had or (order and order["done"])) and not q:
            step(True, f"{name} hat Sonarr geladen, die Datei ist dort schon abgeholt. Der leere Ordner ist richtig so")
            step(None, "Fehlt die Folge in Plex, hängt es beim Umwandeln oder Einsortieren. Ist die Datei weg, lädt „Suchen“ sie neu")
            return
        step(True if ep.get("monitored") else None if not order else False,
             f"{name} ist Sonarr-Folge {ep['id']}, überwacht: {'ja' if ep.get('monitored') else 'nein'}")
        if q:
            msgs = [m for s in q.get("statusMessages") or [] for m in s.get("messages") or []]
            step(q.get("trackedDownloadStatus") not in ("warning", "error"),
                 f"{name} ist in der Warteschlange: " + (q.get("errorMessage") or next(iter(msgs), "") or q.get("status") or "?"))
            return
        found = await sonarr.call("GET", "/release", params={"episodeId": ep["id"]}, timeout=LIVE)
        good = [r for r in found if not r.get("rejected")]
        if not found:
            step(False, f"Probesuche: Kein Indexer liefert etwas zu {name}")
        elif good:
            step(True, f"Probesuche: {len(found)} Treffer, {len(good)} brauchbar. „Suchen“ sollte die Folge laden")
        else:
            top = Counter(x for r in found for x in r.get("rejections") or []).most_common(3)
            step(False, f"Probesuche: {len(found)} Treffer, alle abgelehnt. Gründe: " + "; ".join(f"{t} ({n}×)" for t, n in top))

    async def settle(self, result: dict) -> None:
        """Folge ist in Plex, egal woher: nicht weiter überwachen und den Auftrag vergessen.
        Sonst lüde Sonarr eine Folge doppelt, die inzwischen auf anderem Weg kam."""
        missing = {r["key"]: {e["id"] for x in r["seasons"] for e in x["missing"]}
                   for r in result["shows"] if not r.get("error")}
        gone = [r for r in self.db.fetch_all() if r["show"] in missing and r["episode"] not in missing[r["show"]]]
        if not gone:
            return
        async with self.client() as sonarr:
            on = []
            ids = [r["sonarr_id"] for r in gone if not r["done"]]
            for i in range(0, len(ids), 100):
                got = await sonarr.call("GET", "/episode", params=[("episodeIds", x) for x in ids[i:i + 100]])
                on += [e["id"] for e in got if e.get("monitored")]
            if on:
                await sonarr.call("PUT", "/episode/monitor", json={"episodeIds": on, "monitored": False})
        self.db.fetch_drop([r["episode"] for r in gone])

    async def adopt(self) -> None:
        """Fertige Downloads einsortieren lassen, die Sonarr nur wegen des Seriennamens festhält.
        Heißt das Release anders als die Serie in Sonarr, erkennt Sonarr sie nur an der TheTVDB-ID und importiert nicht selbst.
        Nur für Folgen, die Herald beauftragt hat, und nur wenn Sonarr darin genau diese Folge erkennt und nichts einwendet."""
        mine = {r["sonarr_id"] for r in self.db.fetch_all() if not r["done"]}
        async with self.client() as sonarr:
            for ep, q in (await sonarr.queue()).items():
                did = q.get("downloadId") or ""
                past = self._adopted.get(did, {"n": 0, "at": 0.0, "why": ""})
                if ep not in mine or not did or not only_by_id(q) or past["n"] >= 3 or time.monotonic() < past["at"]:
                    continue
                mark = self._adopted[did] = {"n": past["n"] + 1, "at": time.monotonic() + 600, "why": ""}
                name = q.get("title") or did
                files = await sonarr.call("GET", "/manualimport", params={"downloadId": did, "filterExistingFiles": "true"}, timeout=LIVE)
                f = files[0] if len(files) == 1 else {}
                why = "; ".join(r.get("reason", "") for r in f.get("rejections") or [])
                if not f or why or (f.get("series") or {}).get("id") != q.get("seriesId") or [e["id"] for e in f.get("episodes") or []] != [ep]:
                    mark["why"] = why or ("Folge nicht eindeutig" if f else f"{len(files)} Dateien statt einer")
                    log.warning("Sonarr: %s bitte von Hand importieren (Activity → Queue): %s", name, mark["why"])
                    continue
                keep = ("path", "folderName", "quality", "languages", "releaseGroup", "indexerFlags", "releaseType")
                await sonarr.call("POST", "/command", json={"name": "ManualImport", "importMode": "auto", "files": [
                    {**{k: f[k] for k in keep if k in f}, "seriesId": q["seriesId"], "episodeIds": [ep], "downloadId": did}]})
                log.info("Sonarr: Import angestoßen für %s (Serie nur an der ID erkannt)", name)

    async def collected(self, show: str = "") -> None:
        """Bei geladenen Folgen nachsehen lassen, ob die Datei noch bei Sonarr liegt. Erst danach geht „Suchen“ wieder."""
        ids = [r["sonarr_id"] for r in self.db.fetch_all() if r["done"] and show in ("", r["show"])]
        if not ids:
            return
        async with self.client() as sonarr:
            here = set()
            for i in range(0, len(ids), 100):
                got = await sonarr.call("GET", "/episode", params=[("episodeIds", x) for x in ids[i:i + 100]])
                here |= {e["seriesId"] for e in got if e.get("hasFile")}
            for sid in sorted(here):
                await sonarr.rescan(sid)

    async def orders(self) -> dict[int, dict]:
        """Stand je beauftragter Folge, Schlüssel ist die TheTVDB-Folgen-ID."""
        rows = self.db.fetch_all()
        if not rows:
            return {}
        async with self.client() as sonarr:
            queue = await sonarr.queue()
            files: dict[int, bool] = {}
            ids = [r["sonarr_id"] for r in rows]
            for i in range(0, len(ids), 100):
                got = await sonarr.call("GET", "/episode", params=[("episodeIds", x) for x in ids[i:i + 100]])
                files |= {e["id"]: bool(e.get("hasFile")) for e in got}
            # Geladen: nicht weiter überwachen. Sonst lädt Sonarr die Folge neu, sobald die Datei umzieht
            fresh = [r for r in rows if not r["done"] and files.get(r["sonarr_id"])]
            if fresh:
                await sonarr.call("PUT", "/episode/monitor",
                                  json={"episodeIds": [r["sonarr_id"] for r in fresh], "monitored": False})
                self.db.fetch_done([r["episode"] for r in fresh])
                log.info("Sonarr: %d Folge(n) geladen", len(fresh))
        out = {}
        for r in rows:
            q = queue.get(r["sonarr_id"])
            if q:
                size, left = q.get("size") or 0, q.get("sizeleft") or 0
                bad = q.get("trackedDownloadStatus") in ("warning", "error")
                why = q.get("errorMessage") or next(
                    (m for s in q.get("statusMessages") or [] for m in s.get("messages") or []), "")
                tried = self._adopted.get(q.get("downloadId") or "", {})
                if not r["done"] and only_by_id(q) and not tried.get("why") and tried.get("n", 0) < 3:
                    out[r["episode"]] = {"state": "loading", "text": "wird importiert", "why": ""}
                    continue
                if tried.get("why"):
                    why = f"Bitte in Sonarr von Hand importieren (Activity → Queue): {tried['why']}"
                pct = f" {round(100 * (1 - left / size))} %" if size else ""
                out[r["episode"]] = {"state": "problem" if bad else "loading",
                                     "text": "hängt" if bad else f"lädt{pct}", "why": why}
            elif files.get(r["sonarr_id"]):
                out[r["episode"]] = {"state": "done", "text": "geladen", "why": ""}
            elif r["done"]:  # Datei liegt nicht mehr bei Sonarr, z. B. schon verschoben
                out[r["episode"]] = {"state": "moved", "text": "geladen, abgeholt", "why": ""}
            elif r["sonarr_id"] in files:
                out[r["episode"]] = {"state": "wanted", "text": "gesucht", "why": ""}
        return out

    async def watch(self, result: Callable[[], dict], every: int = 300) -> None:
        """Offene Aufträge auch ohne geöffnete WebGUI verfolgen."""
        full = time.monotonic()  # nach dem Start gleich einmal alles nachsehen
        while True:
            await asyncio.sleep(min(every, 30))
            c = self.store.get()["sonarr"]
            if not c["url"] or not c["key"] or not self.db.fetch_all():
                continue
            try:
                if time.monotonic() < full:  # dazwischen nur fertige Downloads annehmen
                    if any(not r["done"] for r in self.db.fetch_all()):
                        await self.adopt()
                    continue
                full = time.monotonic() + every
                await self.settle(result())
                await self.adopt()
                await self.collected()
                await self.orders()
            except SonarrError as e:
                log.warning("%s", e)
            except Exception:
                log.exception("Sonarr: Stand nicht lesbar")
