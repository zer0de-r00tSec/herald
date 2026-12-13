"""Prüfschleife: neue Einträge in Plex finden, einordnen, formatieren, verschicken."""
from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import OrderedDict

from .config import SettingsStore
from .context import Context, auto_links, build_context, sample_context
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


def _ago(ts: int | float) -> str:
    d = int(time.time() - ts)
    if d < 0:
        return "in der Zukunft"
    if d < 120:
        return f"vor {d} s"
    if d < 7200:
        return f"vor {d // 60} min"
    if d < 172800:
        return f"vor {d // 3600} h"
    return f"vor {d // 86400} Tagen"


def _when(ts: int | float) -> str:
    return time.strftime("%d.%m. %H:%M:%S", time.localtime(ts))


def _name(i: dict) -> str:
    if i.get("type") == "episode":
        return (f"{i.get('grandparentTitle', '?')} S{int(i.get('parentIndex') or 0):02d}"
                f"E{int(i.get('index') or 0):02d}")
    if i.get("type") == "album":
        return f"{i.get('parentTitle', '?')} – {i.get('title', '?')}"
    return f"{i.get('title', '?')}" + (f" ({i['year']})" if i.get("year") else "")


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
        self._preview_cache: dict[tuple, tuple[float, tuple]] = {}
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

    def _idle(self, msg: str) -> None:
        log.warning("Prüfung übersprungen: %s", msg)
        self.status.update(state="idle", message=msg)

    def _error(self, msg: str) -> None:
        log.error("Fehler: %s", msg)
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
            self._idle("Plex ist noch nicht eingerichtet")
            return
        libs = [k for k in s["libraries"] if only is None or k in only]
        if not libs:
            self._idle("Keine Bibliothek ausgewählt")
            return
        targets, cfg_errors = build_targets(s["notifiers"])
        if not targets:
            self._idle("Kein Ziel aktiv" + (f" ({cfg_errors[0]})" if cfg_errors else ""))
            return

        sent, send_errors = 0, []
        log.debug("Prüfung startet (%d Bibliothek(en), Ziele: %s, Wartezeit %d s)",
                 len(libs), ", ".join(t.name for t in targets), s["delay"])
        for e in cfg_errors:
            log.warning("Ziel-Konfiguration: %s", e)
        try:
            async with Plex(s["plex"]["url"], s["plex"]["token"]) as plex:
                server = await self._server(plex)
                sections = {sec["key"]: sec for sec in await plex.sections()}
                now = time.time()
                for key in libs:
                    sec = sections.get(key)
                    if not sec:
                        log.warning("Bibliothek %s gibt es in Plex nicht (mehr) – bitte in den Einstellungen prüfen", key)
                        continue
                    lib = sec["title"]
                    log.info("Prüfe %s …", lib)
                    baseline = self.db.baseline(key)
                    if baseline is None:
                        baseline = self.db.ensure_baseline(key)
                        log.info("[%s] Startpunkt neu gesetzt auf %s – nur was danach dazukommt wird angekündigt",
                                 lib, _when(baseline))
                        continue
                    items = await plex.recent(key, sec["type"], FETCH_SIZE)
                    if not items:
                        log.info("[%s] Plex liefert keine Einträge", lib)
                        continue

                    newer = [i for i in items if int(i.get("addedAt") or 0) > baseline]
                    waiting = [i for i in newer if now - int(i.get("addedAt") or 0) < s["delay"]]
                    ready = [i for i in newer if now - int(i.get("addedAt") or 0) >= s["delay"]]
                    done = self.db.announced_keys([str(i["ratingKey"]) for i in ready])
                    fresh = [i for i in ready if str(i["ratingKey"]) not in done]
                    fresh.sort(key=lambda i: int(i.get("addedAt") or 0))

                    top = items[0]
                    top_at = int(top.get("addedAt") or 0)
                    log.debug("[%s] %d geladen · neuester: %s (%s) · Startpunkt %s · seit Startpunkt %d, "
                              "erledigt %d, wartend %d, fällig %d",
                              lib, len(items), _name(top), _when(top_at), _when(baseline),
                              len(newer), len(done), len(waiting), len(fresh))
                    if fresh:
                        log.info("[%s] %d neu: %s", lib, len(fresh), ", ".join(_name(i) for i in fresh[:5])
                                 + (f" … (+{len(fresh) - 5})" if len(fresh) > 5 else ""))
                    elif not waiting:
                        log.info("[%s] keine Änderungen (zuletzt hinzugefügt: %s, %s)", lib, _name(top), _ago(top_at))
                    if not newer and now - top_at < 86400:
                        log.warning("[%s] '%s' kam %s, also vor dem Startpunkt (%s), und wird deshalb nicht angekündigt",
                                    lib, _name(top), _when(top_at), _when(baseline))
                    for i in waiting:
                        rest = int(s["delay"] - (now - int(i.get("addedAt") or 0)))
                        log.info("[%s] neu, wartet noch %d s auf Metadaten: %s", lib, rest, _name(i))
                    if not fresh:
                        continue

                    cache: dict = {}
                    smart = sec["type"] == "show" and s["options"]["tv_mode"] == "smart"
                    by_season = sec["type"] == "show" and (smart or s["options"]["group_episodes"])
                    for group in group_items(fresh, sec["type"], by_season):
                        if sent >= MAX_MESSAGES:
                            log.info("Limit von %d Nachrichten erreicht – Rest folgt bei der nächsten Prüfung",
                                     MAX_MESSAGES)
                            break
                        kind, extra = SECTION_KIND[sec["type"]], []
                        if smart:
                            kind, extra = await self._classify(plex, group, baseline)
                            log.debug("[%s] %s → eingeordnet als %s", lib, _name(group[0]), kind)
                        if kind == "skip":
                            log.info("[%s] %d Folge(n) von %s still abgehakt (Serie/Staffel wurde gerade angekündigt)",
                                     lib, len(group), _name(group[0]))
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
        if not sent:
            log.info("Prüfung fertig – nichts zu senden")
        elif send_errors:
            log.warning("Prüfung fertig: %d Ankündigung(en), davon %d mit Fehler", sent, len(send_errors))
        else:
            log.info("Prüfung fertig: %d Ankündigung(en) verschickt", sent)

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

    def _anchors(self, items: list[dict], section_type: str) -> list[list[dict]]:
        """Mögliche Beispiel-Gruppen: Filme/Alben einzeln, Folgen als zeitgleiche Staffel-Pakete."""
        if section_type != "show":
            return [[i] for i in items]
        out, seen = [], set()
        for i in items:
            cl = self._cluster(items, i)
            sig = tuple(x["ratingKey"] for x in cl)
            if sig not in seen:
                seen.add(sig)
                out.append(cl)
        return out

    async def _context_from(self, plex: Plex, sec: dict, kind: str, pick, s: dict
                            ) -> tuple[Context, bytes | None, str] | None:
        items = await plex.recent(sec["key"], sec["type"], 60)
        groups = self._anchors(items, sec["type"])
        if not groups:
            return None
        group = pick(groups)
        if kind == "episode" and not s["options"]["group_episodes"]:
            group = group[:1]
        ctx = await build_context(plex, group, sec, kind, await self._server(plex))
        return ctx, await plex.image(ctx.poster_path), sec["title"]

    async def preview_context(self, kind: str, seed: int = 0) -> tuple[Context, bytes | None, str, bool]:
        """Zufälliges passendes Beispiel aus Plex (stabil je seed), sonst erfundene Werte.
        Rückgabe: (Kontext, Poster, Bibliothek, echt?)"""
        s = self.store.get()
        cache_key = (kind, seed, s["options"]["group_episodes"])
        hit = self._preview_cache.get(cache_key)
        if hit and time.time() - hit[0] < 300:
            return hit[1]
        result = None
        if s["plex"]["url"] and s["plex"]["token"]:
            want = {"movie": "movie", "album": "artist"}.get(kind, "show")
            rnd = random.Random(seed)
            try:
                async with Plex(s["plex"]["url"], s["plex"]["token"]) as plex:
                    secs = [x for x in await plex.sections() if x["type"] == want]
                    secs.sort(key=lambda x: x["key"] not in s["libraries"])
                    enabled = [x for x in secs if x["key"] in s["libraries"]] or secs
                    rnd.shuffle(enabled)
                    for sec in enabled:
                        got = await self._context_from(plex, sec, kind, rnd.choice, s)
                        if got:
                            result = (*got, True)
                            break
            except PlexError:
                result = None
        if result is None:
            result = (sample_context(kind), None, "Beispiel", False)
        self._preview_cache[cache_key] = (time.time(), result)
        if len(self._preview_cache) > 100:
            self._preview_cache.clear()
        return result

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
        async with Plex(s["plex"]["url"], s["plex"]["token"]) as plex:
            sections = {x["key"]: x for x in await plex.sections()}
            for key in section_keys:
                sec = sections.get(key)
                got = await self._context_from(plex, sec, SECTION_KIND[sec["type"]], lambda g: g[0], s) if sec else None
                if not got:
                    out.append({"library": sec["title"] if sec else key, "title": "",
                                "results": {"Plex": "Bibliothek leer oder nicht gefunden"}})
                    continue
                ctx, poster, lib = got
                msg = self.preview_message(ctx, poster if s["options"].get("poster") else None, lib, None, None, s)
                out.append({"library": lib, "title": ctx.values.get("title", ""),
                            "results": await send_all(targets, msg)})
        return out

    async def scan(self, section_keys: list[str], wait: int = 600) -> None:
        """Plex-Scan anstoßen und warten, bis Plex fertig ist (höchstens `wait` Sekunden)."""
        s = self.store.get()
        async with Plex(s["plex"]["url"], s["plex"]["token"]) as plex:
            names = {x["key"]: x["title"] for x in await plex.sections()}
            for key in section_keys:
                await plex.refresh(key)
                log.info("Plex scannt %s …", names.get(key, key))
            started = time.time()
            await asyncio.sleep(3)
            while time.time() - started < wait:
                busy = [x for x in await plex.sections() if x["key"] in section_keys and x.get("refreshing")]
                if not busy:
                    log.info("Plex-Scan fertig (%d s)", int(time.time() - started))
                    return
                await asyncio.sleep(3)
            log.warning("Plex scannt nach %d s immer noch – prüfe trotzdem", wait)
