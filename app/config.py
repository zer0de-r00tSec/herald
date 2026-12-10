"""Einstellungen: eine JSON-Datei in CONFIG_DIR, per WebGUI editierbar."""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path

APP_NAME = "Herald"
VERSION = "0.1.0"


def _config_dir() -> Path:
    env = os.environ.get("CONFIG_DIR")
    if env:
        return Path(env)
    return Path("/config") if Path("/config").is_dir() else Path("./config")


CONFIG_DIR = _config_dir()
SETTINGS_FILE = CONFIG_DIR / "settings.json"
DB_FILE = CONFIG_DIR / "herald.db"

DEFAULT_TEMPLATES = {
    "movie": {
        "title": "🎬 {title} ({year})",
        "body": "{summary}\n\n{resolution} · {duration} · {genres}",
    },
    "episode": {
        "title": "📺 {show} – {se}",
        "body": "{episode_title}\n\n{summary}",
    },
    "album": {
        "title": "🎵 {artist} – {album} ({year})",
        "body": "{summary}",
    },
}

DEFAULTS: dict = {
    "plex": {"url": "", "token": ""},
    "libraries": [],          # Section-Keys, die angekündigt werden
    "interval": 300,          # Sekunden zwischen Prüfungen
    "delay": 120,             # Mindestalter eines Eintrags, damit Plex Metadaten fertig hat
    "options": {
        "poster": True,
        "links": True,
        "group_episodes": True,
    },
    "notifiers": {
        "discord": {"enabled": False, "webhook": ""},
        "telegram": {"enabled": False, "token": "", "chat_id": "", "thread_id": ""},
        "ntfy": {"enabled": False, "url": "https://ntfy.sh", "topic": "", "token": ""},
    },
    "templates": copy.deepcopy(DEFAULT_TEMPLATES),
}


def _merge(base: dict, override: dict) -> dict:
    """Nur bekannte Schlüssel übernehmen, Typen der Defaults behalten."""
    out = copy.deepcopy(base)
    for key, val in (override or {}).items():
        if key not in out:
            continue
        if isinstance(out[key], dict) and isinstance(val, dict):
            out[key] = _merge(out[key], val)
        elif isinstance(out[key], bool):
            out[key] = bool(val)
        elif isinstance(out[key], int):
            try:
                out[key] = int(val)
            except (TypeError, ValueError):
                pass
        elif isinstance(out[key], list):
            out[key] = [str(v) for v in val] if isinstance(val, list) else out[key]
        else:
            out[key] = "" if val is None else str(val)
    return out


class SettingsStore:
    def __init__(self, path: Path = SETTINGS_FILE):
        self.path = path
        self._lock = threading.Lock()
        self._data = self._load()

    def _load(self) -> dict:
        if self.path.exists():
            try:
                return _merge(DEFAULTS, json.loads(self.path.read_text("utf-8")))
            except (OSError, json.JSONDecodeError):
                backup = self.path.with_suffix(".broken.json")
                self.path.replace(backup)
        return copy.deepcopy(DEFAULTS)

    def get(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def save(self, new: dict) -> dict:
        data = _merge(DEFAULTS, new)
        data["interval"] = max(30, data["interval"])
        data["delay"] = max(0, data["delay"])
        data["plex"]["url"] = data["plex"]["url"].strip().rstrip("/")
        for kind, tpl in DEFAULT_TEMPLATES.items():
            for part in ("title", "body"):
                if not data["templates"][kind][part].strip() and part == "title":
                    data["templates"][kind][part] = tpl[part]
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
            self._data = data
        return copy.deepcopy(data)
