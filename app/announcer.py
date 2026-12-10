"""Prüfschleife: neue Einträge in Plex finden, einordnen, formatieren, verschicken."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict

from .config import SettingsStore
from .context import Context, auto_links, build_context, episode_ranges
from .db import DB
from .notifiers import Message, build_targets, send_all
from .plex import Plex, PlexError
from .render import render

log = logging.getLogger("herald")

FETCH_SIZE = 100          # so viele neueste Einträge je Bibliothek pro Prüfung
MAX_MESSAGES = 25         # Obergrenze pro Prüfung, Rest folgt beim nächsten Lauf
MAX_ATTEMPTS = 3          # danach wird ein Eintrag als fehlgeschlagen abgehakt
FOLLOW_UP = 24 * 3600     # Folgen einer frisch angekündigten Serie/Staffel werden so lange nicht einzeln gepostet
SECTION_KIND = {"movie": "movie", "show": "episode", "artist": "album"}


def group_items(items: list[dict], section_type: str, by_season: bool) -> list[list[dict]]:
    if section_type != "show" or not by_season:
        return [[i] for i in items]
    groups: "OrderedDict[tuple, list[dict]]" = OrderedDict()
    for i in items:
        groups.setdefault((i.get("grandparentRatingKey"), i.get("parentIndex")), []).append(i)
    return [sorted(g, key=lambda x: int(x.get("index") or 0)) for g in groups.values()]


async def make_message(plex: Plex, ctx: Context, settings: dict, footer: str,
                       template: str | None = None, html_mode: bool | None = None) -> Message:
    opts = settings["options"]
    tpl = template if template is not None else settings["templates"][ctx.kind]
    html_mode = opts["html"] if html_mode is None else html_mode
    poster = await plex.image(ctx.poster_path) if opts.get("poster") else None
    return Message(
        kind=ctx.kind,
        html=render(tpl, ctx.values, html_mode) or f"<b>{ctx.values.get('title') or 'Neu'}</b>",
        links=auto_links(ctx.values) if opts.get("links") else [],
        poster=poster,
        footer=footer,
    )


class Announcer:
    def __init__(self, store: SettingsStore, db: DB):
        self.store = store
        self.db = db
        self.wake = asyncio.Event()
        self.lock = asyncio.Lock()
        self.failures: dict[str, int] = {}
        self.server: dict = {}
        self._preview_cache: dict[tuple, tuple[float, Context, bytes | None, str]] = {}
        self.status = {"state": "start", "message": "", "last_poll": None, "next_poll": None,
                       "last_error": None, "last_error_ts": None, "running": False}

    # ------------------------------------------------------------ Schleife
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

    async def poll(self, only: list[str] | None = None) -> None:
        async with self.lock:
            self.status["running"] = True
            try:
                await self._poll(only)
            finally:
                self.status["running"] = False

    async def _server(self, plex: Plex) -> dict:
        if not self.server:
            try:
                self.server = await plex.identity()
            except PlexError:
                return {}
        return self.server

    async def _poll(self, only: list[str] | None) -> None:
        s = self.store.get()
        self.status["last_poll"] = int(time.time())
        if not s["plex"]["url"] or not s["plex"]["token"]:
            self.status.update(state="idle", message="Plex ist noch nicht eingerichtet")
            return
        libs = [k for k in s["libraries"] if only is None or k in only]
        if not libs:
            self.status.update(state="idle", message="Keine Bibliothek ausgewählt")
            return
        targets, cfg_errors = build_targets(s["notifiers"])
        if not targets:
            self.status.update(state="idle", message="Kein Ziel aktiv" + (f" ({cfg_errors[0]})" if cfg_errors else ""))
            return

        sent, send_errors = 0, []
        try:
            async with Plex(s["plex"]["url"], s["plex"]["token"]) as plex:
                server = await self._server(plex)
                sections = {sec["key"]: sec for sec in await plex.sections()}
                now = time.time()
                for key in libs:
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
                    if not fresh:
                        continue

                    cache: dict = {}
                    smart = sec["type"] == "show" and s["options"]["tv_mode"] == "smart"
                    by_season = sec["type"] == "show" and (smart or s["options"]["group_episodes"])
                    for group in group_items(fresh, sec["type"], by_season):
                        if sent >= MAX_MESSAGES:
                            break
                        kind, extra = SECTION_KIND[sec["type"]], []
                        if smart:
                            kind, extra = await self._classify(plex, group, baseline)
                        if kind == "skip":
                            self._mark(group, sec, "inbegriffen")
                            continue
                        parts = [group]
                        if kind == "episode" and not s["options"]["group_episodes"]:
                            parts = [[i] for i in group]
                        for part in parts:
                            err = await self._announce(plex, part, sec, kind, extra, s, server, targets, cache)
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

    async def _classify(self, plex: Plex, group: list[dict], baseline: int) -> tuple[str, list[str]]:
        """Neue Serie, neue Staffel oder neue Folge(n)?"""
        first = group[0]
        show_rk, season_rk = str(first.get("grandparentRatingKey") or ""), str(first.get("parentRatingKey") or "")
        show_key, season_key = f"show:{show_rk}", f"season:{season_rk}"
        recent = time.time() - FOLLOW_UP

        async def all_new(rk: str) -> bool:
            if not rk:
                return False
            try:
                leaves = await plex.all_leaves(rk)
            except PlexError:
                return False
            return bool(leaves) and min(int(e.get("addedAt") or 0) for e in leaves) > baseline

        show_at, season_at = self.db.announced_at(show_key), self.db.announced_at(season_key)
        if show_at is None and await all_new(show_rk):
            return "show", [show_key, season_key]
        if show_at and show_at > recent:
            return "skip", []
        if season_at is None and await all_new(season_rk):
            return "season", [season_key]
        if season_at and season_at > recent:
            return "skip", []
        return "episode", []

    def _mark(self, group: list[dict], sec: dict, status: str, extra: list[str] | None = None) -> None:
        keys = [(str(i["ratingKey"]), sec["key"], int(i.get("addedAt") or 0)) for i in group]
        keys += [(k, sec["key"], 0) for k in (extra or [])]
        self.db.mark(keys, status)
        for k, *_ in keys:
            self.failures.pop(k, None)

    async def _announce(self, plex: Plex, group: list[dict], sec: dict, kind: str, extra: list[str],
                        s: dict, server: dict, targets: list, cache: dict) -> str | None:
        """Eine Gruppe verschicken. Gibt den ersten Fehler zurück (oder None)."""
        ctx = await build_context(plex, group, sec, kind, server, cache)
        msg = await make_message(plex, ctx, s, sec["title"])
        title = ctx.values.get("title", "")
        results = await send_all(targets, msg)
        errors = [e for e in results.values() if e]

        if len(errors) < len(results):
            status = "ok" if not errors else "teilweise"
            self._mark(group, sec, status, extra)
            self.db.log(kind, title, sec["title"], status, "; ".join(errors))
            log.info("Angekündigt [%s]: %s (%s)", kind, title, ", ".join(n for n, e in results.items() if not e))
            return errors[0] if errors else None

        keys = [str(i["ratingKey"]) for i in group]
        attempts = max(self.failures.get(k, 0) for k in keys) + 1
        for k in keys:
            self.failures[k] = attempts
        log.warning("Senden fehlgeschlagen (%s/%s): %s – %s", attempts, MAX_ATTEMPTS, title, errors)
        if attempts >= MAX_ATTEMPTS:
            self._mark(group, sec, "fehler", extra)
            self.db.log(kind, title, sec["title"], "fehler", "; ".join(errors))
        return errors[0]

    # ------------------------------------------------------------ Vorschau & Test
    @staticmethod
    def _cluster(items: list[dict], anchor: dict) -> list[dict]:
        """Folgen derselben Staffel, die etwa zeitgleich mit `anchor` hinzugefügt wurden."""
        at = int(anchor.get("addedAt") or 0)
        same = [i for i in items
                if i.get("parentRatingKey") == anchor.get("parentRatingKey")
                and abs(int(i.get("addedAt") or 0) - at) <= 3600]
        return sorted(same, key=lambda x: int(x.get("index") or 0))

    async def preview_items(self, section_key: str) -> list[dict]:
        """Auswahl für die Vorschau: die neuesten Einträge (Folgen als Staffel-Pakete)."""
        s = self.store.get()
        async with Plex(s["plex"]["url"], s["plex"]["token"]) as plex:
            sec = next((x for x in await plex.sections() if x["key"] == section_key), None)
            if not sec:
                raise PlexError("Bibliothek nicht gefunden")
            items = await plex.recent(section_key, sec["type"], 60)
        out, seen = [], set()
        for i in items:
            if sec["type"] == "show":
                cl = self._cluster(items, i)
                sig = tuple(x["ratingKey"] for x in cl)
                if sig in seen:
                    continue
                seen.add(sig)
                rng = episode_ranges([int(x.get("index") or 0) for x in cl]).replace(", ", ",")
                label = f"{i.get('grandparentTitle', '')} – S{int(i.get('parentIndex') or 0):02d}{rng}"
            elif sec["type"] == "artist":
                label = f"{i.get('parentTitle', '')} – {i.get('title', '')}"
            else:
                label = f"{i.get('title', '')}" + (f" ({i['year']})" if i.get("year") else "")
            out.append({"key": str(i["ratingKey"]), "label": label})
            if len(out) >= 15:
                break
        return out

    async def preview_context(self, section_key: str, kind: str | None = None,
                              item: str | None = None) -> tuple[Context, bytes | None, str]:
        """Neuesten (oder gewählten) Eintrag als Kontext (60 s zwischengespeichert)."""
        s = self.store.get()
        cache_key = (section_key, kind, item, s["options"]["group_episodes"])
        hit = self._preview_cache.get(cache_key)
        if hit and time.time() - hit[0] < 60:
            return hit[1], hit[2], hit[3]
        async with Plex(s["plex"]["url"], s["plex"]["token"]) as plex:
            server = await self._server(plex)
            sec = next((x for x in await plex.sections() if x["key"] == section_key), None)
            if not sec:
                raise PlexError("Bibliothek nicht gefunden")
            items = await plex.recent(section_key, sec["type"], 60)
            if not items:
                raise PlexError("Bibliothek ist leer")
            anchor = next((i for i in items if str(i["ratingKey"]) == str(item)), items[0]) if item else items[0]
            default = SECTION_KIND[sec["type"]]
            kind = kind if kind and (sec["type"] == "show") == (kind in ("show", "season", "episode")) else default
            if sec["type"] == "show":
                group = self._cluster(items, anchor)
                if kind == "episode" and not s["options"]["group_episodes"]:
                    group = [anchor]
            else:
                group = [anchor]
            ctx = await build_context(plex, group, sec, kind, server)
            poster = await plex.image(ctx.poster_path)
        self._preview_cache[cache_key] = (time.time(), ctx, poster, sec["title"])
        if len(self._preview_cache) > 100:
            self._preview_cache.clear()
        return ctx, poster, sec["title"]

    def preview_message(self, ctx: Context, poster: bytes | None, footer: str,
                        template: str | None, html_mode: bool | None, settings: dict | None = None) -> Message:
        s = settings or self.store.get()
        tpl = template if template is not None else s["templates"][ctx.kind]
        mode = s["options"]["html"] if html_mode is None else html_mode
        return Message(
            kind=ctx.kind,
            html=render(tpl, ctx.values, mode) or "<b>(leer)</b>",
            links=auto_links(ctx.values) if s["options"].get("links") else [],
            poster=poster,
            footer=footer,
        )

    async def test_send(self, section_keys: list[str]) -> list[dict]:
        """Neuesten Eintrag je Bibliothek an alle aktiven Ziele schicken (ohne Abhaken)."""
        s = self.store.get()
        targets, cfg_errors = build_targets(s["notifiers"])
        if not targets:
            raise PlexError(cfg_errors[0] if cfg_errors else "Kein Ziel aktiv")
        out = []
        for key in section_keys:
            self._preview_cache.clear()
            try:
                ctx, poster, lib = await self.preview_context(key)
            except PlexError as e:
                out.append({"library": key, "title": "", "results": {"Plex": str(e)}})
                continue
            msg = self.preview_message(ctx, poster, lib, None, None, s)
            out.append({"library": lib, "title": ctx.values.get("title", ""), "results": await send_all(targets, msg)})
        return out

    async def scan(self, section_keys: list[str]) -> None:
        s = self.store.get()
        async with Plex(s["plex"]["url"], s["plex"]["token"]) as plex:
            for key in section_keys:
                await plex.refresh(key)
