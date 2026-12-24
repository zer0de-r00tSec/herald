"""Fehlende Folgen über Sonarr suchen. Zugeordnet wird über die TheTVDB-Folgen-ID, nie über Nummern."""
from __future__ import annotations

import asyncio
import logging
import time

import httpx

from .config import SettingsStore
from .db import DB

log = logging.getLogger("herald")

ADD_WAIT = 120  # Sekunden, bis Sonarr die Folgenliste einer neuen Serie geladen haben muss
POLL = 2.0


class SonarrError(Exception):
    pass


class Sonarr:
    def __init__(self, url: str, key: str, transport: httpx.AsyncBaseTransport | None = None):
        if not url.strip() or not key.strip():
            raise SonarrError("Sonarr-URL und API-Key fehlen (Einstellungen)")
        # wie bei Plex: im LAN meist http oder eigenes Zertifikat
        self.client = httpx.AsyncClient(base_url=url.strip().rstrip("/") + "/api/v3", timeout=60, verify=False,
                                        headers={"X-Api-Key": key.strip()}, transport=transport)

    async def __aenter__(self) -> "Sonarr":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.client.aclose()

    async def call(self, method: str, path: str, **kw):
        try:
            r = await self.client.request(method, path, **kw)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise SonarrError(f"Sonarr nicht erreichbar: {e.__class__.__name__}") from e
        if r.status_code in (401, 403):
            raise SonarrError("Sonarr lehnt den API-Key ab")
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

    async def series(self, tvdb_id: int) -> dict | None:
        rows = await self.call("GET", "/series", params={"tvdbId": tvdb_id})
        return next((s for s in rows if s.get("tvdbId") == tvdb_id), None)

    async def episodes(self, series_id: int) -> list[dict]:
        return await self.call("GET", "/episode", params={"seriesId": series_id})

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


def in_folder(path: str, root: str) -> bool:
    root = root.rstrip("/\\")
    return path.startswith((root + "/", root + "\\"))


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
        self.lock = asyncio.Lock()  # zwei Klicks dürfen dieselbe Serie nicht doppelt anlegen

    def client(self) -> Sonarr:
        c = self.store.get()["sonarr"]
        return Sonarr(c["url"], c["key"], self.transport)

    async def search(self, result: dict, show_key: str, ids: list[int]) -> str:
        show, ids, whole = wanted_of(result, show_key, ids)
        cfg = self.store.get()["sonarr"]
        notes = []
        async with self.lock, self.client() as sonarr:
            tvdb = int(show["tvdb_id"])
            series = await sonarr.series(tvdb)
            if not series:
                if not cfg["root"] or not cfg["profile"]:
                    raise SonarrError("Erst unter Einstellungen → Sonarr Ordner und Qualitätsprofil wählen")
                log.info("Sonarr: lege %s an (Ordner %s)", show["title"], cfg["root"])
                series = await sonarr.add(tvdb, cfg["root"], cfg["profile"])
            elif cfg["root"] and not in_folder(series.get("path") or "", cfg["root"]):
                notes.append(f"Achtung: Sonarr führt die Serie schon unter {series.get('path')}, dort landen die Folgen.")
            known = {e["tvdbId"]: e for e in await sonarr.episodes(series["id"]) if e.get("tvdbId")}
            queue = await sonarr.queue()
            hits = [known[i] for i in ids if i in known]
            todo = [e for e in hits if not e.get("hasFile") and e["id"] not in queue]
            if n := len(ids) - len(hits):
                notes.append(f"{n} kennt Sonarr nicht.")
            if n := sum(bool(e.get("hasFile")) for e in hits):
                notes.append(f"{n} hat Sonarr schon als Datei.")
            if n := sum(e["id"] in queue and not e.get("hasFile") for e in hits):
                notes.append(f"{n} lädt bereits.")
            if todo:
                # überwacht: Findet die Suche jetzt nichts, greift Sonarr später von selbst zu
                await sonarr.call("PUT", "/episode/monitor",
                                  json={"episodeIds": [e["id"] for e in todo], "monitored": True})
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
                pct = f" {round(100 * (1 - left / size))} %" if size else ""
                out[r["episode"]] = {"state": "problem" if bad else "loading",
                                     "text": "hängt" if bad else f"lädt{pct}", "why": why}
            elif files.get(r["sonarr_id"]):
                out[r["episode"]] = {"state": "done", "text": "geladen", "why": ""}
            elif r["done"]:  # Datei liegt nicht mehr bei Sonarr, z. B. schon verschoben
                out[r["episode"]] = {"state": "moved", "text": "war geladen", "why": ""}
            elif r["sonarr_id"] in files:
                out[r["episode"]] = {"state": "wanted", "text": "gesucht", "why": ""}
        return out

    async def watch(self, every: int = 300) -> None:
        """Offene Aufträge auch ohne geöffnete WebGUI verfolgen."""
        while True:
            await asyncio.sleep(every)
            c = self.store.get()["sonarr"]
            if not c["url"] or not c["key"] or all(r["done"] for r in self.db.fetch_all()):
                continue
            try:
                await self.orders()
            except SonarrError as e:
                log.warning("%s", e)
            except Exception:
                log.exception("Sonarr: Stand nicht lesbar")
