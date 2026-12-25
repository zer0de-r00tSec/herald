"""Lücken: welche Folgen kennt TheTVDB, die in Plex fehlen? Liest nur, ändert nichts an Plex oder Dateien."""
from __future__ import annotations

import asyncio
import json
import logging
import ntpath
import posixpath
import re
import time
from collections import defaultdict
from datetime import date

from .config import SettingsStore
from .context import guids
from .db import DB
from .match import Episode, Local, match, norm, parse_filename
from .plex import Plex, PlexError
from .tvdb import Tvdb, TvdbError

log = logging.getLogger("herald")

CACHE_TTL = 24 * 3600
PARALLEL = 4
WATCH = 300  # Sekunden zwischen zwei Blicken auf die Folgenzahlen in Plex
_LEGACY = re.compile(r"(?:thetvdb://|hama://tvdb\d?-)(\d+)")


def tvdb_id(meta: dict) -> str:
    """TheTVDB-ID aus den Plex-IDs, auch von den alten Agenten (TheTVDB, HAMA)."""
    found = guids(meta).get("tvdb", "")
    if not found:
        m = _LEGACY.search(meta.get("guid") or "")
        found = m[1] if m else ""
    return found if found.isdigit() else ""


def to_local(items: list[dict]) -> list[Local]:
    out = []
    for i in items:
        ep = guids(i).get("tvdb", "")
        base = dict(plex_title=i.get("title") or "", plex_season=i.get("parentIndex"), plex_number=i.get("index"),
                    tvdb_id=int(ep) if ep.isdigit() else None, duration=int(i.get("duration") or 0))
        paths = [p["file"] for m in i.get("Media") or [] for p in m.get("Part") or [] if p.get("file")]
        out += [Local(path=p, **base) for p in paths or [""]]
    return out


_SEASON_DIR = re.compile(r"^(season|staffel|series|specials?|s)[ ._-]*\d*$", re.I)
_VIDEO = re.compile(r"\.(mkv|mp4|m4v|avi|ts|m2ts|mov|wmv|mpe?g|webm|flv|ogm|divx|iso|vob)$", re.I)


def show_roots(files: list[str], library: list[str]) -> list[str]:
    """Serienordner aus den bekannten Dateien ableiten. Nie der Bibliotheksordner selbst."""
    path = ntpath if any("\\" in f for f in files) else posixpath
    out = []
    for f in files:
        d = path.dirname(f)
        if _SEASON_DIR.match(path.basename(d)):
            d = path.dirname(d)
        if d and d not in out:
            out.append(d)
    bad = {x.rstrip("/\\") for x in library}
    return [d for d in out if d.rstrip("/\\") not in bad and path.dirname(d) != d]


def to_episodes(base: list[dict], langs: list[tuple[str, list[dict]]]) -> list[Episode]:
    names: dict[int, list[str]] = defaultdict(list)
    german = set()
    for lang, rows in langs:
        for r in rows:
            if r.get("name"):
                names[r["id"]].append(r["name"])
                if lang == "deu":
                    german.add(r["id"])
    out = {}
    for r in base:
        if r.get("seasonNumber") is None or r.get("number") is None:
            continue
        titles = names[r["id"]] + ([r["name"]] if r.get("name") else [])
        out[r["id"]] = Episode(id=r["id"], season=r["seasonNumber"], number=r["number"],
                               absolute=r.get("absoluteNumber") or None, aired=r.get("aired") or "",
                               names=list(dict.fromkeys(titles)), german=r["id"] in german)
    return list(out.values())


def summarize(episodes: list[Episode], res: dict, specials: bool, today: str) -> dict:
    """Ergebnis je Staffel. Noch nicht (oder ohne Datum) ausgestrahlte Folgen gelten nie als fehlend."""
    seasons = []
    by_season: dict[int, list[Episode]] = defaultdict(list)
    for e in episodes:
        if e.season > 0 or specials:
            by_season[e.season].append(e)
    for num, eps in sorted(by_season.items()):
        row = {"season": num, "total": 0, "have": 0, "missing": [], "unsure": []}
        for e in sorted(eps, key=lambda x: x.number):
            info = {"id": e.id, "number": e.number, "absolute": e.absolute, "title": e.title, "aired": e.aired, "german": e.german}
            if e.id in res["have"]:
                row["have"] += 1
            elif e.id in res["unsure"]:
                row["unsure"].append({**info, "why": res["unsure"][e.id][:3]})
            elif e.id in res.get("disk", {}):  # Datei ist da, nur in Plex nicht (oder falsch) einsortiert
                row["unsure"].append({**info, "disk": True, "why": res["disk"][e.id][:3]})
            elif e.aired and e.aired <= today:
                row["missing"].append(info)
            else:
                continue
            row["total"] += 1
        if row["total"]:
            seasons.append(row)
    return {"seasons": seasons, "conflicts": res["conflicts"], "unknown": res["unknown"], "shifted": res["shifted"]}


def folder_of(files: list[str], folders: list[str]) -> str:
    """Bibliotheksordner, in dem die Serie liegt. Leer, wenn die Bibliothek nur einen hat."""
    if len(folders) < 2:
        return ""
    for f in sorted(folders, key=len, reverse=True):
        root = f.rstrip("/\\")
        if any(p.startswith((root + "/", root + "\\")) for p in files):
            return f
    return ""


class Gaps:
    def __init__(self, store: SettingsStore, db: DB):
        self.store = store
        self.db = db
        self.task: asyncio.Task | None = None
        self._owners: dict[str, asyncio.Task] = {}
        self._browse_warned = False
        self.rev = 0  # zählt von selbst geprüfte Serien, damit eine offene WebGUI nachlädt
        self._moved: dict[str, int] = {}  # Serie → neue Folgenzahl, die sich noch bestätigen muss
        self.progress = {"running": False, "done": 0, "total": 0, "error": ""}

    def start(self, libraries: list[str] | None = None, fresh: bool = False, show: str = "") -> bool:
        if self.progress["running"]:
            return False
        self.progress = {"running": True, "done": 0, "total": 0, "error": "", "show": show}
        self.task = asyncio.create_task(self._job(self.recheck(show) if show else self.run(libraries, fresh)))
        return True

    async def _job(self, work) -> None:
        try:
            await work
        except (PlexError, TvdbError) as e:
            self.progress["error"] = str(e)
            log.error("Lücken: %s", e)
        except Exception as e:
            self.progress["error"] = f"Unerwarteter Fehler: {e}"
            log.exception("Lücken: Suche fehlgeschlagen")
        finally:
            self.progress["running"] = False

    async def _rows(self, tvdb: Tvdb, sid: str, lang: str, fresh: bool) -> list[dict]:
        key = f"tvdb:{sid}:{lang or 'orig'}"
        if not fresh:
            hit = self.db.cache_get(key, CACHE_TTL)
            if hit is not None:
                return json.loads(hit)
        keep = ("id", "name", "seasonNumber", "number", "absoluteNumber", "aired")
        rows = [{k: r.get(k) for k in keep} for r in await tvdb.episodes(sid, lang) if r.get("id")]
        self.db.cache_set(key, json.dumps(rows, ensure_ascii=False))
        return rows

    async def _show(self, plex: Plex, tvdb: Tvdb, sec: dict, show: dict, specials: bool, fresh: bool) -> dict:
        out = {"key": str(show["ratingKey"]), "title": show.get("title", "?"), "year": show.get("year"),
               "library": sec["title"], "library_key": sec["key"], "folder": "",
               "added": int(show.get("addedAt") or 0), "leaves": int(show.get("leafCount") or 0), "tvdb_id": tvdb_id(show), "error": "",
               "seasons": [], "conflicts": [], "unknown": [], "shifted": False}
        try:
            local = to_local(await plex.all_leaves(out["key"]))
            out["folder"] = folder_of([l.path for l in local], sec.get("folders") or [])
            if not out["tvdb_id"]:
                out["error"] = "Plex kennt keine TheTVDB-ID zu dieser Serie"
                return out
            base, deu = await asyncio.gather(self._rows(tvdb, out["tvdb_id"], "", fresh),
                                             self._rows(tvdb, out["tvdb_id"], "deu", fresh))
            if not base:
                out["error"] = "TheTVDB liefert keine Folgen"
                return out
            langs = [("deu", deu)]
            episodes = to_episodes(base, langs)
            known = {norm(n) for e in episodes for n in e.names}
            if any(norm(parse_filename(l.path).title) not in known | {""} for l in local):
                langs.append(("eng", await self._rows(tvdb, out["tvdb_id"], "eng", fresh)))
                episodes = to_episodes(base, langs)
            res = await asyncio.to_thread(match, episodes, local)
            today = date.today().isoformat()
            if any(x["missing"] for x in summarize(episodes, res, specials, today)["seasons"]):
                res["disk"] = await self._on_disk(plex, sec, episodes, local, res)
        except (PlexError, TvdbError) as e:
            if getattr(e, "fatal", False):
                raise
            out["error"] = str(e)
            return out
        out.update(summarize(episodes, res, specials, today))
        n = sum(len(s["missing"]) for s in out["seasons"])
        u = sum(len(s["unsure"]) for s in out["seasons"])
        log.debug("Lücken: %s – %d fehlen, %d unsicher, %d Widersprüche, %d Dateien nicht zugeordnet",
                  out["title"], n, u, len(out["conflicts"]), len(out["unknown"]))
        return out

    async def _on_disk(self, plex: Plex, sec: dict, episodes: list[Episode], local: list[Local],
                       res: dict) -> dict[int, list[str]]:
        """Bevor etwas „fehlt“ heißt: Liegt die Datei im Serienordner, nur Plex zeigt sie nicht bei dieser Serie?"""
        known = {l.path for l in local if l.path}
        found: list[str] = []
        try:
            for root in show_roots(sorted(known), sec.get("folders") or []):
                folders, files = await plex.browse(root)
                found += files
                for sub in folders:
                    found += (await plex.browse(sub))[1]
        except PlexError as e:
            log.log(logging.DEBUG if self._browse_warned else logging.WARNING,
                    "Lücken: Serienordner über Plex nicht lesbar, Prüfung auf vorhandene Dateien entfällt: %s", e)
            self._browse_warned = True
            return {}
        extra = [f for f in dict.fromkeys(found) if f not in known and _VIDEO.search(f)]
        # nur Dateien mit Folgennummer, sonst zählen Trailer und Bonusmaterial mit
        extra = [f for f in extra if (p := parse_filename(f)).episodes or p.absolute is not None]
        if not extra:
            return {}
        if sec["key"] not in self._owners:
            self._owners[sec["key"]] = asyncio.create_task(self._load_owners(plex, sec["key"]))
        owners = await self._owners[sec["key"]]
        out: dict[int, list[str]] = {}
        for f in extra:
            hit = await asyncio.to_thread(match, episodes, local + [Local(path=f)])
            name = re.split(r"[\\/]", f)[-1]
            why = (f"„{name}“ liegt im Ordner, Plex führt sie aber unter {owners[f]}" if f in owners else
                   f"„{name}“ liegt im Ordner, Plex hat sie aber nicht eingelesen. „Neu prüfen“ lässt Plex den Ordner scannen")
            for i in hit["have"] - res["have"]:
                out.setdefault(i, []).append(why)
        return out

    @staticmethod
    async def _load_owners(plex: Plex, section: str) -> dict[str, str]:
        """Datei → Folge, der Plex sie zugeordnet hat, über die ganze Bibliothek."""
        try:
            items = await plex.section_episodes(section)
        except PlexError as e:
            log.warning("Lücken: Folgenliste der Bibliothek nicht lesbar: %s", e)
            return {}
        return {p["file"]: f"„{i.get('grandparentTitle', '?')}“ S{int(i.get('parentIndex') or 0):02d}"
                           f"E{int(i.get('index') or 0):02d}"
                for i in items for m in i.get("Media") or [] for p in m.get("Part") or [] if p.get("file")}

    async def run(self, libraries: list[str] | None = None, fresh: bool = False) -> None:
        s = self.store.get()
        self._owners = {}
        self._browse_warned = False
        started = time.time()
        async with Tvdb(s["tvdb"]["key"], s["tvdb"]["pin"]) as tvdb, \
                Plex(s["plex"]["url"], s["plex"]["token"], timeout=60) as plex:
            await tvdb.login()
            wanted = s["libraries"] if libraries is None else libraries
            secs = [x for x in await plex.sections() if x["type"] == "show" and x["key"] in wanted]
            if not secs:
                raise PlexError("Keine Serien-Bibliothek ausgewählt")
            todo = [(sec, show) for sec in secs for show in await plex.shows(sec["key"])]
            self.progress["total"] = len(todo)
            log.info("Lücken: prüfe %d Serie(n) in %s", len(todo), ", ".join(x["title"] for x in secs))
            gate = asyncio.Semaphore(PARALLEL)

            async def one(sec: dict, show: dict) -> dict:
                async with gate:
                    r = await self._show(plex, tvdb, sec, show, s["tvdb"]["specials"], fresh)
                    self.progress["done"] += 1
                    return r

            tasks = [asyncio.create_task(one(*t)) for t in todo]
            try:
                shows = await asyncio.gather(*tasks)
            except BaseException:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
        shows.sort(key=lambda x: x["title"].casefold())
        self.db.cache_set("gaps:result", json.dumps(
            {"ts": int(time.time()), "libraries": [x["title"] for x in secs], "keys": [x["key"] for x in secs],
             "shows": shows}, ensure_ascii=False))
        log.info("Lücken: fertig nach %d s – %d Folge(n) fehlen, %d unsicher, %d Serie(n) nicht prüfbar",
                 int(time.time() - started),
                 sum(len(x["missing"]) for r in shows for x in r["seasons"]),
                 sum(len(x["unsure"]) for r in shows for x in r["seasons"]),
                 sum(bool(r["error"]) for r in shows))

    async def watch(self) -> None:
        while True:
            await asyncio.sleep(WATCH)
            try:
                await self.tick()
            except (PlexError, TvdbError) as e:
                log.warning("Lücken: Neues in Plex nicht prüfbar: %s", e)
            except Exception:
                log.exception("Lücken: Neues in Plex nicht prüfbar")

    async def tick(self) -> None:
        """Hat eine Serie in Plex plötzlich mehr oder weniger Folgen, wird sie von selbst neu geprüft."""
        s = self.store.get()
        raw = json.loads(self.db.cache_get("gaps:result") or "{}")
        rows = {r["key"]: r for r in raw.get("shows", [])}
        if not rows or not s["tvdb"]["key"] or self.progress["running"]:
            return
        now: dict[str, int] = {}
        async with Plex(s["plex"]["url"], s["plex"]["token"], timeout=60) as plex:
            for sec in sorted({r["library_key"] for r in rows.values()}):
                now |= {str(x["ratingKey"]): int(x.get("leafCount") or 0) for x in await plex.shows(sec)}
        if self.progress["running"]:  # inzwischen von Hand gestartet
            return
        if any("leaves" not in r for r in rows.values()):  # Ergebnis von vor v0.4.1: ab jetzt zählen
            for k, r in rows.items():
                r.setdefault("leaves", now.get(k, 0))
            self.db.cache_set("gaps:result", json.dumps(raw, ensure_ascii=False))
        changed = {k: now[k] for k, r in rows.items() if k in now and now[k] != r["leaves"]}
        # erst wenn die Zahl zweimal gleich ist: Dann ist Plex mit dem Einlesen fertig
        ready = [k for k, n in changed.items() if self._moved.get(k) == n]
        self._moved = {k: n for k, n in changed.items() if k not in ready}
        if ready:
            self.progress = {"running": True, "done": 0, "total": len(ready), "error": ""}
            self.task = asyncio.create_task(self._job(self._auto(ready)))
            await self.task

    async def _auto(self, keys: list[str]) -> None:
        for n, key in enumerate(keys, 1):
            await self.recheck(key, scan=False)
            self.progress.update(done=n, total=len(keys))
            self.rev += 1

    async def recheck(self, key: str, scan: bool = True) -> None:
        """Eine Serie nach einer Korrektur neu prüfen. Umbenanntes sieht Plex erst nach einem Scan,
        deshalb scannt Plex vorher den Ordner dieser Serie (nicht, wenn Plex selbst Neues gemeldet hat)."""
        s = self.store.get()
        self.progress["total"] = 1
        self._owners = {}
        self._browse_warned = False
        old = next((r for r in self.result()["shows"] if r["key"] == key), None)
        if not old:
            raise PlexError("Serie steht nicht im letzten Ergebnis – bitte einmal alles suchen")
        async with Tvdb(s["tvdb"]["key"], s["tvdb"]["pin"]) as tvdb, \
                Plex(s["plex"]["url"], s["plex"]["token"], timeout=60) as plex:
            await tvdb.login()
            sec = next((x for x in await plex.sections() if x["key"] == old["library_key"]), None)
            if not sec:
                raise PlexError(f"Bibliothek {old['library']} gibt es in Plex nicht mehr")
            show = await plex.metadata(key)
            for loc in (show.get("Location") or []) if scan else []:
                if loc.get("path"):
                    log.info("Lücken: Plex scannt %s …", loc["path"])
                    await plex.refresh(sec["key"], loc["path"])
            if scan:
                await self._scan_done(plex, sec["key"])
                show = await plex.metadata(key)
            row = await self._show(plex, tvdb, sec, show, s["tvdb"]["specials"], scan)
        if row["error"] and not scan:  # altes Ergebnis behalten, der nächste Durchgang versucht es wieder
            log.warning("Lücken: %s nicht neu geprüft: %s", row["title"], row["error"])
            return
        raw = json.loads(self.db.cache_get("gaps:result") or "{}")
        raw["shows"] = [row if r["key"] == key else r for r in raw.get("shows", [])]
        self.db.cache_set("gaps:result", json.dumps(raw, ensure_ascii=False))
        self.progress["done"] = 1
        log.info("Lücken: %s neu geprüft – %d fehlen, %d unsicher", row["title"],
                 sum(len(x["missing"]) for x in row["seasons"]), sum(len(x["unsure"]) for x in row["seasons"]))

    @staticmethod
    async def _scan_done(plex: Plex, section: str, wait: int = 180) -> None:
        end = time.time() + wait
        while time.time() < end:
            await asyncio.sleep(3)
            if not any(x["key"] == section and x["refreshing"] for x in await plex.sections()):
                return
        log.warning("Lücken: Plex scannt nach %d s immer noch – prüfe trotzdem", wait)

    def result(self) -> dict:
        raw = self.db.cache_get("gaps:result")
        data = json.loads(raw) if raw else {"ts": None, "libraries": [], "shows": []}
        return {**data, "ignored": self.db.gap_ignored(), "progress": self.progress, "rev": self.rev}
