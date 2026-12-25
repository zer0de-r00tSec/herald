"""Einstellungen: eine JSON-Datei in CONFIG_DIR, per WebGUI editierbar."""
from __future__ import annotations

import copy
import html
import json
import os
import threading
from pathlib import Path

APP_NAME = "Herald"
VERSION = "0.5.0"


def _config_dir() -> Path:
    env = os.environ.get("CONFIG_DIR")
    if env:
        return Path(env)
    return Path("/config") if Path("/config").is_dir() else Path("./config")


CONFIG_DIR = _config_dir()
SETTINGS_FILE = CONFIG_DIR / "settings.json"
DB_FILE = CONFIG_DIR / "herald.db"

DEFAULT_TEMPLATES = {
    "movie": (
        "🎬 Neuer Film: <b>{title}</b> ({year})\n"
        "\n"
        "{summary}\n"
        "\n"
        "🎞️ Genre: <b>{genres}</b>\n"
        "⭐ Bewertung: <b>{rating}/10</b>\n"
        "⏳ Laufzeit: <b>{duration_hm}</b>\n"
        "📀 {video_resolution} · {video_dynamic_range} · {audio_channels}\n"
        "🗣️ Sprachen: {audio_languages}\n"
        "\n"
        "🔗 <a href=\"{imdb_url}\">IMDb</a>"
    ),
    "show": (
        "📺 Neue Serie gestartet!\n"
        "🎬 Titel: <b>{show_name}</b> ({year})\n"
        "\n"
        "{summary}\n"
        "\n"
        "✨ Details\n"
        "🎞️ Genre: <b>{genres}</b>\n"
        "⭐ Bewertung: <b>{rating}/10</b>\n"
        "📦 Umfang: <b>{season_count} Staffel(n), {show_episode_count} Folgen</b>\n"
        "\n"
        "🔗 Mehr Infos: {thetvdb_url}"
    ),
    "season": (
        "📀 Neue Staffel verfügbar!\n"
        "📺 Serie: <b>{show_name}</b>\n"
        "🎬 Staffel: <b>{season_num00}</b> · {season_episode_count} Folgen\n"
        "\n"
        "✨ Details\n"
        "🎞️ Genre: <b>{genres}</b>\n"
        "⭐ Bewertung: <b>{rating}/10</b>\n"
        "\n"
        "🔗 Mehr Infos: {thetvdb_url}"
    ),
    "episode": (
        "🎞️ Neue Episode eingetroffen!\n"
        "📺 Serie: <b>{show_name}</b>\n"
        "🎬 Staffel: <b>{season_num00}</b>\n"
        "🎬 Folge: <b>{episode_num00} – {episode_name}</b>\n"
        "⏳ Laufzeit: <b>{duration} Min.</b>\n"
        "\n"
        "🔥 Jetzt anschauen und genießen!"
    ),
    "album": (
        "🎵 Neues Album: <b>{artist_name} – {album_name}</b> ({year})\n"
        "\n"
        "💿 {track_count} Titel · {genres}\n"
        "🏷️ Label: {record_label}\n"
        "\n"
        "{summary}"
    ),
}

DEFAULTS: dict = {
    "plex": {"url": "", "token": ""},
    "tvdb": {"key": "", "pin": "", "specials": False},  # nur für „Lücken“
    "sonarr": {                  # fehlende Folgen suchen lassen
        "url": "", "key": "",
        "root": "",              # leer = Ordner mit dem Namen der Plex-Bibliothek
        "profile": 0,            # 0 = das erste
        "auto": False,           # von selbst melden, sonst nur auf Knopfdruck
        "hour": 5,               # Stunde der täglichen Suche
        "per_day": 50,           # höchstens so viele Meldungen in 24 Stunden, 0 = unbegrenzt
        "german": False,         # nur Folgen mit deutschem Titel von selbst melden
    },
    "libraries": [],          # Section-Keys, die angekündigt werden
    "interval": 300,          # Sekunden zwischen Prüfungen
    "delay": 120,             # Mindestalter eines Eintrags, damit Plex Metadaten fertig hat
    "options": {
        "poster": True,
        "links": False,          # IMDb/TMDB-Links automatisch unten anhängen
        "group_episodes": True,
        "html": True,            # Vorlagen sind HTML
        "tv_mode": "smart",      # smart = Serie/Staffel/Folge unterscheiden, episodes = immer Folgen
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


def _migrate(data: dict) -> dict:
    """v0.1: Vorlagen waren {title, body} als reiner Text -> eine HTML-Vorlage."""
    tpls = data.get("templates") or {}
    if any(isinstance(v, dict) for v in tpls.values()):
        new = {}
        for kind, v in tpls.items():
            if isinstance(v, dict):
                title = html.escape(v.get("title", ""), quote=False)
                body = html.escape(v.get("body", ""), quote=False)
                new[kind] = f"<b>{title}</b>" + (f"\n\n{body}" if body.strip() else "")
            else:
                new[kind] = v
        data["templates"] = new
        data.setdefault("options", {})["html"] = True
    return data


class SettingsStore:
    def __init__(self, path: Path = SETTINGS_FILE):
        self.path = path
        self._lock = threading.Lock()
        self._data = self._load()

    def _load(self) -> dict:
        if self.path.exists():
            try:
                return _merge(DEFAULTS, _migrate(json.loads(self.path.read_text("utf-8"))))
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
        data["sonarr"]["hour"] = min(23, max(0, data["sonarr"]["hour"]))
        data["sonarr"]["per_day"] = max(0, data["sonarr"]["per_day"])
        data["plex"]["url"] = data["plex"]["url"].strip().rstrip("/")
        for kind, tpl in DEFAULT_TEMPLATES.items():
            if not data["templates"][kind].strip():
                data["templates"][kind] = tpl
        if data["options"]["tv_mode"] not in ("smart", "episodes"):
            data["options"]["tv_mode"] = "smart"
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
