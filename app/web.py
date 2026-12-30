"""WebGUI + JSON-API."""
from __future__ import annotations

import asyncio
import base64
import copy
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .announcer import Announcer
from .config import APP_NAME, DB_FILE, DEFAULT_TEMPLATES, VERSION, SettingsStore
from .db import DB
from . import logbuf
from .gaps import Gaps
from .notifiers import NOTIFIERS, Message, NotifyError, build_targets, send_all
from .placeholders import IMPORTANT, KIND_LABELS, catalog_json
from .plex import Plex, PlexError
from .reporter import Reporter
from .sonarr import Fetcher, Sonarr, SonarrError
from .tvdb import Tvdb, TvdbError

log = logging.getLogger("herald")
logbuf.install()  # auch wenn uvicorn app.web:app direkt startet
STATIC = Path(__file__).parent / "static"

store = SettingsStore()
db = DB(DB_FILE)
announcer = Announcer(store, db)
gaps = Gaps(store, db)
fetcher = Fetcher(store, db)
reporter = Reporter(store, db, gaps, fetcher)

WEB_USER = os.environ.get("WEBUI_USER", "admin")
WEB_PASS = os.environ.get("WEBUI_PASSWORD", "")


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(announcer.run_forever())
    watchers = [asyncio.create_task(fetcher.watch(gaps.result)), asyncio.create_task(gaps.watch()),
                asyncio.create_task(reporter.watch())]
    log.info("%s %s gestartet", APP_NAME, VERSION)
    yield
    task.cancel()
    for w in watchers:
        w.cancel()


app = FastAPI(title=APP_NAME, version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """Optionaler Passwortschutz über WEBUI_PASSWORD."""
    if WEB_PASS and request.url.path != "/healthz":
        ok = False
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(user, WEB_USER) and secrets.compare_digest(pw, WEB_PASS)
            except (ValueError, UnicodeDecodeError):
                ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": f'Basic realm="{APP_NAME}"'})
    return await call_next(request)


def _fail(msg: str, code: int = 400):
    raise HTTPException(status_code=code, detail=msg)


# ------------------------------------------------------------------ Seiten
@app.get("/", include_in_schema=False)
async def index():
    # Version an den Adressen: Nach einem Update holt der Browser Skript und Stil neu
    html = re.sub(r'(/static/[\w.-]+)"', rf'\1?v={VERSION}"', (STATIC / "index.html").read_text("utf-8"))
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})


class Static(StaticFiles):
    def file_response(self, *args, **kwargs):
        r = super().file_response(*args, **kwargs)
        r.headers["Cache-Control"] = "no-cache"   # immer nachfragen, unverändert = 304
        return r


app.mount("/static", Static(directory=STATIC), name="static")


@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"ok": True}


# ------------------------------------------------------------------ API
@app.get("/api/meta")
async def meta():
    return {"name": APP_NAME, "version": VERSION, "catalog": catalog_json(), "important": IMPORTANT,
            "kinds": KIND_LABELS, "default_templates": DEFAULT_TEMPLATES}


@app.get("/api/settings")
async def get_settings():
    return store.get()


@app.put("/api/settings")
async def put_settings(data: dict = Body(...)):
    before = set(store.get()["libraries"])
    saved = store.save(data)
    # neu aktivierte Bibliotheken starten "ab jetzt" – kein Nachposten alter Einträge
    for key in saved["libraries"]:
        if key not in before or db.baseline(key) is None:
            db.ensure_baseline(key)
            log.info("Bibliothek %s aktiviert – Startpunkt ist jetzt", key)
    for key in before - set(saved["libraries"]):
        log.info("Bibliothek %s deaktiviert – Startpunkt gelöscht", key)
    db.drop_baselines_except(saved["libraries"])
    log.info("Einstellungen gespeichert (Prüfintervall %d s, Wartezeit %d s)", saved["interval"], saved["delay"])
    announcer.trigger()
    return saved


@app.post("/api/plex/connect")
async def plex_connect(data: dict = Body(...)):
    url = (data.get("url") or "").strip()
    token = (data.get("token") or "").strip()
    try:
        async with Plex(url, token) as plex:
            ident = await plex.identity()
            sections = await plex.sections()
    except PlexError as e:
        _fail(str(e))
    return {**ident, "libraries": sections}


@app.post("/api/notify/test/{name}")
async def notify_test(name: str, cfg: dict = Body(...)):
    cls = NOTIFIERS.get(name)
    if not cls:
        _fail("Unbekanntes Ziel", 404)
    try:
        target = cls(cfg)
    except NotifyError as e:
        _fail(str(e))
    msg = Message(kind="test", html=f"<b>✅ {APP_NAME} Testnachricht</b>\nWenn du das liest, passt die Verbindung.",
                  footer=APP_NAME)
    result = await send_all([target], msg)
    err = next(iter(result.values()))
    if err:
        _fail(err)
    return {"ok": True}


@app.get("/api/log")
async def get_log(after: int = 0, limit: int = 500):
    return {"lines": logbuf.ring.since(after, max(1, min(limit, 2000)))}


@app.delete("/api/log")
async def clear_log():
    logbuf.ring.clear()
    return {"ok": True}


@app.get("/api/status")
async def status():
    s = store.get()
    return {**announcer.status, "interval": s["interval"], "history": db.history(50)}


def _libs(data: dict) -> list[str]:
    enabled = store.get()["libraries"]
    wanted = data.get("libraries")
    if not wanted or wanted == "all":
        return enabled
    return [k for k in wanted if k in enabled]


@app.post("/api/run")
async def run_now(data: dict = Body(default={})):
    libs = _libs(data)
    if not libs:
        _fail("Keine aktive Bibliothek ausgewählt")
    if announcer.lock.locked():
        return {"ok": True, "message": "Prüfung läuft bereits."}
    scan = bool(data.get("scan"))

    async def job():
        try:
            if scan:
                await announcer.scan(libs)
            await announcer.poll(only=libs)
        except PlexError as e:
            log.error("Manuelle Prüfung: %s", e)
        except Exception:
            log.exception("Manuelle Prüfung fehlgeschlagen")

    log.info("Manuelle Prüfung gestartet%s", " mit Plex-Scan" if scan else "")
    asyncio.create_task(job())
    return {"ok": True, "message": ("Plex scannt, danach wird geprüft." if scan
                                    else f"Prüfung gestartet ({len(libs)} Bibliothek(en)).")}


@app.post("/api/test-send")
async def test_send(data: dict = Body(default={})):
    libs = _libs(data)
    if not libs:
        _fail("Keine aktive Bibliothek ausgewählt")
    try:
        return {"results": await announcer.test_send(libs)}
    except PlexError as e:
        _fail(str(e))


@app.post("/api/tvdb/test")
async def tvdb_test(data: dict = Body(...)):
    try:
        async with Tvdb(str(data.get("key") or ""), str(data.get("pin") or "")) as tvdb:
            await tvdb.login()
    except TvdbError as e:
        _fail(str(e))
    return {"ok": True}


@app.get("/api/gaps")
async def get_gaps():
    return {**gaps.result(), "report_error": reporter.error}


@app.get("/api/gaps/progress")
async def gaps_progress():
    return {**gaps.progress, "rev": gaps.rev}


@app.post("/api/gaps/run")
async def gaps_run(data: dict = Body(default={})):
    if not store.get()["tvdb"]["key"]:
        _fail("Erst unter Einstellungen den TheTVDB-API-Key eintragen")
    libs = data.get("libraries")
    started = gaps.start([str(k) for k in libs] if isinstance(libs, list) else None, bool(data.get("fresh")),
                         str(data.get("show") or ""))
    cfg = store.get()["sonarr"]
    if started and data.get("show") and cfg["url"] and cfg["key"]:
        try:  # „Neu prüfen“ gilt auch für den Stand in Sonarr
            await fetcher.collected(str(data["show"]))
        except SonarrError as e:
            log.warning("%s", e)
    return {"ok": True, "message": "Suche gestartet." if started else "Suche läuft bereits."}


@app.post("/api/gaps/ignore")
async def gaps_ignore(data: dict = Body(...)):
    key = str(data.get("key") or "")
    if not key:
        _fail("Schlüssel fehlt")
    db.gap_ignore(key, bool(data.get("on")))
    return {"ignored": db.gap_ignored()}


@app.post("/api/sonarr/connect")
async def sonarr_connect(data: dict = Body(...)):
    try:
        async with Sonarr(str(data.get("url") or ""), str(data.get("key") or "")) as sonarr:
            return await sonarr.options()
    except SonarrError as e:
        _fail(str(e))


@app.post("/api/sonarr/search")
async def sonarr_search(data: dict = Body(...)):
    ids = data.get("episodes")
    if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
        _fail("Folgen fehlen")
    if gaps.progress["running"]:
        _fail("Die Lückensuche läuft noch – danach noch einmal versuchen")
    try:
        return {"ok": True, "message": await fetcher.search(gaps.result(), str(data.get("show") or ""), ids)}
    except SonarrError as e:
        log.error("Sonarr: %s", e)
        _fail(str(e))


@app.post("/api/sonarr/check")
async def sonarr_check(data: dict = Body(default={})):
    ep = data.get("episode")
    return {"steps": await fetcher.check(gaps.result(), str(data.get("show") or ""), ep if isinstance(ep, int) else 0)}


@app.get("/api/sonarr/orders")
async def sonarr_orders():
    cfg = store.get()["sonarr"]
    if not cfg["url"] or not cfg["key"]:
        return {"orders": {}, "error": ""}
    try:
        return {"orders": await fetcher.orders(), "error": ""}
    except SonarrError as e:
        return {"orders": {}, "error": str(e)}


def _draft(data: dict) -> dict:
    s = copy.deepcopy(store.get())
    if isinstance(data.get("options"), dict):
        s["options"].update({k: v for k, v in data["options"].items() if k in s["options"]})
    return s


async def _preview(data: dict):
    kind = data.get("kind")
    if kind not in DEFAULT_TEMPLATES:
        _fail("Unbekannter Typ")
    s = _draft(data)
    try:
        seed = int(data.get("seed") or 0)
    except (TypeError, ValueError):
        seed = 0
    ctx, poster, lib, real = await announcer.preview_context(kind, seed)
    tpl = data.get("template")
    html_mode = data.get("html")
    msg = announcer.preview_message(ctx, poster if s["options"].get("poster") else None, lib,
                                    tpl if isinstance(tpl, str) else None,
                                    bool(html_mode) if html_mode is not None else None, s)
    return ctx, msg, real


@app.post("/api/preview/render")
async def preview_render(data: dict = Body(...)):
    ctx, msg, real = await _preview(data)
    title, md = msg.title_and_markdown()
    return {
        "kind": ctx.kind,
        "real": real,
        "library": msg.footer,
        "item": ctx.values.get("title", ""),
        "values": ctx.values,
        "poster": ("data:image/jpeg;base64," + base64.b64encode(msg.poster).decode()) if msg.poster else None,
        "telegram": msg.telegram(1024 if msg.poster else 4096),
        "discord": {"title": title, "description": md},
    }


@app.post("/api/preview/send")
async def preview_send(data: dict = Body(...)):
    ctx, msg, _ = await _preview(data)
    targets, cfg_errors = build_targets(store.get()["notifiers"])
    if not targets:
        _fail(cfg_errors[0] if cfg_errors else "Kein Ziel aktiv")
    results = await send_all(targets, msg)
    errors = [e for e in results.values() if e]
    if len(errors) == len(results):
        _fail("; ".join(errors), 502)
    return {"ok": True, "title": ctx.values.get("title", ""), "results": results}
