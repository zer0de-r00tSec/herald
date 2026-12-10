"""WebGUI + JSON-API."""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .announcer import PLACEHOLDERS, Announcer
from .config import APP_NAME, DB_FILE, DEFAULT_TEMPLATES, VERSION, SettingsStore
from .db import DB
from .notifiers import NOTIFIERS, Message, NotifyError, send_all
from .plex import Plex, PlexError

log = logging.getLogger("herald")
STATIC = Path(__file__).parent / "static"

store = SettingsStore()
db = DB(DB_FILE)
announcer = Announcer(store, db)

WEB_USER = os.environ.get("WEBUI_USER", "admin")
WEB_PASS = os.environ.get("WEBUI_PASSWORD", "")


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(announcer.run_forever())
    log.info("%s %s gestartet", APP_NAME, VERSION)
    yield
    task.cancel()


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
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"ok": True}


# ------------------------------------------------------------------ API
@app.get("/api/meta")
async def meta():
    return {"name": APP_NAME, "version": VERSION, "placeholders": PLACEHOLDERS,
            "default_templates": DEFAULT_TEMPLATES}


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
    db.drop_baselines_except(saved["libraries"])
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
    msg = Message(kind="test", title=f"✅ {APP_NAME} Testnachricht",
                  body="Wenn du das liest, passt die Verbindung.", footer=APP_NAME)
    result = await send_all([target], msg)
    err = next(iter(result.values()))
    if err:
        _fail(err)
    return {"ok": True}


@app.get("/api/status")
async def status():
    s = store.get()
    return {**announcer.status, "interval": s["interval"], "history": db.history(50)}


@app.post("/api/run")
async def run_now():
    announcer.trigger()
    return {"ok": True}


@app.post("/api/preview/{section_key}")
async def preview(section_key: str):
    try:
        msg, results = await announcer.preview(section_key)
    except PlexError as e:
        _fail(str(e))
    errors = {k: v for k, v in results.items() if v}
    return JSONResponse(
        {"title": msg.title, "body": msg.body, "results": results},
        status_code=200 if len(errors) < len(results) else 502,
    )
