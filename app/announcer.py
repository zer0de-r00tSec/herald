"""Prüfschleife: neue Einträge in Plex finden, gruppieren, formatieren, verschicken."""
from __future__ import annotations

import asyncio
import logging
import re
import string
import time
from collections import OrderedDict

from .config import SettingsStore
from .db import DB
from .notifiers import Message, build_targets, send_all
from .plex import Plex, PlexError

log = logging.getLogger("herald")

FETCH_SIZE = 100          # so viele neueste Einträge je Bibliothek pro Prüfung
MAX_MESSAGES = 25         # Obergrenze pro Prüfung, Rest folgt beim nächsten Lauf
SUMMARY_MAX = 350
MAX_ATTEMPTS = 3          # danach wird ein Eintrag als fehlgeschlagen abgehakt

PLACEHOLDERS = {
    "movie": ["title", "year", "summary", "resolution", "duration", "genres", "rating", "studio", "library"],
    "episode": ["show", "se", "season", "episodes", "episode_title", "count", "summary", "year",
                "resolution", "library"],
    "album": ["artist", "album", "year", "tracks", "genres", "summary", "library"],
}


# ---------------------------------------------------------------- Formatierung
class _Safe(dict):
    def __missing__(self, key):
        return ""


def render(template: str, values: dict) -> str:
    try:
        out = string.Formatter().vformat(template, (), _Safe(values))
    except (ValueError, IndexError, KeyError, AttributeError):
        out = template
    out = re.sub(r"\s*\(\s*\)", "", out)               # leere "()" bei fehlendem Jahr
    out = re.sub(r"[ \t]*·[ \t]*(?:·[ \t]*)+", " · ", out)  # doppelte Trenner bei leeren Werten
    out = re.sub(r"[ \t]*·[ \t]*$", "", out, flags=re.M)       # hängende Trenner
    out = re.sub(r"^[ \t]*·[ \t]*", "", out, flags=re.M)
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def _short(text: str | None, limit: int = SUMMARY_MAX) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",.;: ") + " …"


def _resolution(item: dict) -> str:
    media = (item.get("Media") or [{}])[0]
    res = str(media.get("videoResolution", "")).lower()
    return {"4k": "4K", "sd": "SD"}.get(res, f"{res}p" if res.isdigit() else res.upper())


def _duration(ms) -> str:
    try:
        minutes = int(ms) // 60000
    except (TypeError, ValueError):
        return ""
    if not minutes:
        return ""
    h, m = divmod(minutes, 60)
    return f"{h}h {m:02d}m" if h else f"{m} min"


def _tags(item: dict, key: str, n: int = 3) -> str:
    return ", ".join(t.get("tag", "") for t in (item.get(key) or [])[:n] if t.get("tag"))


def _links(meta: dict, kind: str) -> list[tuple[str, str]]:
    out = []
    for g in meta.get("Guid") or []:
        gid = g.get("id", "")
        scheme, _, val = gid.partition("://")
        if not val:
            continue
        if scheme == "imdb":
            out.append(("IMDb", f"https://www.imdb.com/title/{val}/"))
        elif scheme == "tmdb":
            out.append(("TMDB", f"https://www.themoviedb.org/{'tv' if kind == 'episode' else 'movie'}/{val}"))
        elif scheme == "tvdb" and kind == "episode":
            out.append(("TVDB", f"https://thetvdb.com/dereferrer/series/{val}"))
        elif scheme == "mbid":
            out.append(("MusicBrainz", f"https://musicbrainz.org/release-group/{val}"))
    order = {"IMDb": 0, "TMDB": 1, "TVDB": 2}
    return sorted(out, key=lambda x: order.get(x[0], 9))


def _episode_ranges(numbers: list[int]) -> str:
    nums = sorted(set(numbers))
    parts, start, prev = [], None, None
    for n in nums + [None]:
        if start is None:
            start = prev = n
        elif n is not None and n == prev + 1:
            prev = n
        else:
            parts.append(f"E{start:02d}" if start == prev else f"E{start:02d}–E{prev:02d}")
            start = prev = n
    return ", ".join(parts)


# ---------------------------------------------------------------- Gruppierung
def group_items(items: list[dict], section_type: str, group_episodes: bool) -> list[list[dict]]:
    if section_type != "show" or not group_episodes:
        return [[i] for i in items]
    groups: "OrderedDict[tuple, list[dict]]" = OrderedDict()
    for i in items:
        key = (i.get("grandparentRatingKey"), i.get("parentIndex"))
        groups.setdefault(key, []).append(i)
    return [sorted(g, key=lambda x: int(x.get("index") or 0)) for g in groups.values()]


async def build_message(plex: Plex, group: list[dict], section: dict, settings: dict) -> Message:
    opts = settings["options"]
    tpl = settings["templates"]
    first = group[0]
    lib = section["title"]

    if section["type"] == "movie":
        kind = "movie"
        values = {
            "title": first.get("title", ""), "year": first.get("year", ""),
            "summary": _short(first.get("summary")), "resolution": _resolution(first),
            "duration": _duration(first.get("duration")), "genres": _tags(first, "Genre"),
            "rating": first.get("contentRating", ""), "studio": first.get("studio", ""),
            "library": lib,
        }
        link_meta, poster_path = first, first.get("thumb")

    elif section["type"] == "show":
        kind = "episode"
        show = {}
        if first.get("grandparentRatingKey"):
            try:
                show = await plex.metadata(str(first["grandparentRatingKey"]))
            except PlexError:
                show = {}
        season = int(first.get("parentIndex") or 0)
        eps = [int(i.get("index") or 0) for i in group]
        single = len(group) == 1
        se = f"S{season:02d}{_episode_ranges(eps).replace(', ', ',')}" if eps else f"S{season:02d}"
        values = {
            "show": first.get("grandparentTitle", ""), "season": season,
            "episodes": _episode_ranges(eps), "se": se, "count": len(group),
            "episode_title": first.get("title", "") if single else f"{len(group)} neue Folgen",
            "summary": _short(first.get("summary") if single and first.get("summary") else show.get("summary")),
            "year": show.get("year", first.get("year", "")),
            "resolution": _resolution(first), "library": lib,
        }
        link_meta = show or first
        poster_path = first.get("grandparentThumb") or show.get("thumb") or first.get("parentThumb")

    else:  # Musik: Alben
        kind = "album"
        values = {
            "artist": first.get("parentTitle", ""), "album": first.get("title", ""),
            "year": first.get("year", ""), "tracks": first.get("leafCount", ""),
            "genres": _tags(first, "Genre"), "summary": _short(first.get("summary")), "library": lib,
        }
        link_meta, poster_path = first, first.get("thumb")

    poster = None
    if opts.get("poster"):
        poster = await plex.image(poster_path)

    return Message(
        kind=kind,
        title=render(tpl[kind]["title"], values) or values.get("title") or values.get("show") or "Neu",
        body=render(tpl[kind]["body"], values),
        links=_links(link_meta, kind) if opts.get("links") else [],
        poster=poster,
        footer=lib,
    )


# ---------------------------------------------------------------- Schleife
class Announcer:
    def __init__(self, store: SettingsStore, db: DB):
        self.store = store
        self.db = db
        self.wake = asyncio.Event()
        self.lock = asyncio.Lock()
        self.failures: dict[str, int] = {}
        self.status = {"state": "start", "message": "", "last_poll": None, "next_poll": None,
                       "last_error": None, "last_error_ts": None}

    def trigger(self) -> None:
        self.wake.set()

    async def run_forever(self) -> None:
        while True:
            try:
                await self.poll()
            except Exception as e:  # die Schleife darf nie sterben
                log.exception("Prüfung fehlgeschlagen")
                self._error(f"Unerwarteter Fehler: {e}")
            interval = self.store.get()["interval"]
            self.status["next_poll"] = int(time.time()) + interval
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()

    def _error(self, msg: str) -> None:
        self.status.update(state="error", message=msg, last_error=msg, last_error_ts=int(time.time()))

    async def poll(self) -> None:
        async with self.lock:
            await self._poll()

    async def _poll(self) -> None:
        s = self.store.get()
        self.status["last_poll"] = int(time.time())
        if not s["plex"]["url"] or not s["plex"]["token"]:
            self.status.update(state="idle", message="Plex ist noch nicht eingerichtet")
            return
        if not s["libraries"]:
            self.status.update(state="idle", message="Keine Bibliothek ausgewählt")
            return
        targets, cfg_errors = build_targets(s["notifiers"])
        if not targets:
            self.status.update(state="idle", message="Kein Ziel aktiv" + (f" ({cfg_errors[0]})" if cfg_errors else ""))
            return

        sent, send_errors = 0, []
        try:
            async with Plex(s["plex"]["url"], s["plex"]["token"]) as plex:
                sections = {sec["key"]: sec for sec in await plex.sections()}
                now = time.time()
                for key in s["libraries"]:
                    sec = sections.get(key)
                    if not sec:
                        continue
                    baseline = self.db.baseline(key)
                    if baseline is None:
                        self.db.ensure_baseline(key)
                        continue
                    items = await plex.recent(key, sec["type"], FETCH_SIZE)
                    fresh = [i for i in items
                             if int(i.get("addedAt") or 0) > baseline
                             and now - int(i.get("addedAt") or 0) >= s["delay"]]
                    done = self.db.announced_keys([str(i["ratingKey"]) for i in fresh])
                    fresh = [i for i in fresh if str(i["ratingKey"]) not in done]
                    fresh.sort(key=lambda i: int(i.get("addedAt") or 0))

                    for group in group_items(fresh, sec["type"], s["options"]["group_episodes"]):
                        if sent >= MAX_MESSAGES:
                            break
                        err = await self._announce(plex, group, sec, s, targets)
                        if err:
                            send_errors.append(err)
                        sent += 1
        except PlexError as e:
            self._error(str(e))
            return

        if send_errors:
            self._error(send_errors[-1])
        elif cfg_errors:
            self.status.update(state="warn", message=cfg_errors[0])
        else:
            self.status.update(state="ok", message=f"{sent} Ankündigung(en)" if sent else "Nichts Neues")

    async def _announce(self, plex: Plex, group: list[dict], sec: dict, s: dict, targets: list) -> str | None:
        """Eine Gruppe verschicken. Gibt den ersten Fehler zurück (oder None)."""
        msg = await build_message(plex, group, sec, s)
        results = await send_all(targets, msg)
        errors = [e for e in results.values() if e]
        keys = [(str(i["ratingKey"]), sec["key"], int(i.get("addedAt") or 0)) for i in group]

        if len(errors) < len(results):
            status = "ok" if not errors else "teilweise"
            self.db.mark(keys, status)
            for k, *_ in keys:
                self.failures.pop(k, None)
            self.db.log(msg.kind, msg.title, sec["title"], status, "; ".join(errors))
            log.info("Angekündigt: %s (%s)", msg.title, ", ".join(n for n, e in results.items() if not e))
            return errors[0] if errors else None

        # alles fehlgeschlagen -> nächster Lauf versucht es erneut, nach MAX_ATTEMPTS aufgeben
        attempts = max(self.failures.get(k, 0) for k, *_ in keys) + 1
        for k, *_ in keys:
            self.failures[k] = attempts
        log.warning("Senden fehlgeschlagen (%s/%s): %s – %s", attempts, MAX_ATTEMPTS, msg.title, errors)
        if attempts >= MAX_ATTEMPTS:
            self.db.mark(keys, "fehler")
            for k, *_ in keys:
                self.failures.pop(k, None)
            self.db.log(msg.kind, msg.title, sec["title"], "fehler", "; ".join(errors))
        return errors[0]

    async def preview(self, section_key: str) -> tuple[Message, dict]:
        """Neuesten Eintrag einer Bibliothek als Test schicken (wird nicht abgehakt)."""
        s = self.store.get()
        targets, cfg_errors = build_targets(s["notifiers"])
        if not targets:
            raise PlexError(cfg_errors[0] if cfg_errors else "Kein Ziel aktiv")
        async with Plex(s["plex"]["url"], s["plex"]["token"]) as plex:
            sec = next((x for x in await plex.sections() if x["key"] == section_key), None)
            if not sec:
                raise PlexError("Bibliothek nicht gefunden")
            items = await plex.recent(section_key, sec["type"], 30)
            if not items:
                raise PlexError("Bibliothek ist leer")
            group = group_items(items, sec["type"], s["options"]["group_episodes"])[0]
            msg = await build_message(plex, group, sec, s)
        return msg, await send_all(targets, msg)
