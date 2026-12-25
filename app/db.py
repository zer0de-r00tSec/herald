"""SQLite: was schon angekündigt wurde, Startpunkte je Bibliothek, Verlauf."""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS announced (
    rating_key   TEXT PRIMARY KEY,
    section      TEXT NOT NULL,
    added_at     INTEGER NOT NULL,
    announced_at INTEGER NOT NULL,
    status       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS baselines (
    section TEXT PRIMARY KEY,
    ts      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      INTEGER NOT NULL,
    kind    TEXT NOT NULL,
    title   TEXT NOT NULL,
    library TEXT NOT NULL,
    status  TEXT NOT NULL,
    detail  TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cache (
    key  TEXT PRIMARY KEY,
    ts   INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gap_ignore (
    key TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS fetch (
    episode   INTEGER PRIMARY KEY,  -- TheTVDB-Folgen-ID
    show      TEXT NOT NULL,        -- Plex-ratingKey
    sonarr_id INTEGER NOT NULL,
    ts        INTEGER NOT NULL,
    done      INTEGER NOT NULL DEFAULT 0  -- 1 = Datei war in Sonarr, Überwachung wieder aus
);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # --- Startpunkte: alles was vor dem Aktivieren einer Bibliothek da war, wird nie gepostet
    def baseline(self, section: str) -> int | None:
        with self._lock:
            row = self.conn.execute("SELECT ts FROM baselines WHERE section=?", (section,)).fetchone()
        return row["ts"] if row else None

    def ensure_baseline(self, section: str, ts: int | None = None) -> int:
        with self._lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO baselines(section, ts) VALUES(?, ?)",
                (section, int(ts if ts is not None else time.time())),
            )
            self.conn.commit()
        return self.baseline(section)  # type: ignore[return-value]

    def drop_baselines_except(self, sections: list[str]) -> None:
        """Deaktivierte Bibliotheken vergessen: beim erneuten Aktivieren gibt es keinen Rückstau."""
        with self._lock:
            if sections:
                marks = ",".join("?" * len(sections))
                self.conn.execute(f"DELETE FROM baselines WHERE section NOT IN ({marks})", sections)
            else:
                self.conn.execute("DELETE FROM baselines")
            self.conn.commit()

    # --- angekündigte Einträge
    def announced_keys(self, keys: list[str]) -> set[str]:
        if not keys:
            return set()
        with self._lock:
            marks = ",".join("?" * len(keys))
            rows = self.conn.execute(
                f"SELECT rating_key FROM announced WHERE rating_key IN ({marks})", keys
            ).fetchall()
        return {r["rating_key"] for r in rows}

    def announced_at(self, key: str) -> int | None:
        with self._lock:
            row = self.conn.execute("SELECT announced_at FROM announced WHERE rating_key=?", (key,)).fetchone()
        return row["announced_at"] if row else None

    def mark(self, items: list[tuple[str, str, int]], status: str) -> None:
        now = int(time.time())
        with self._lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO announced(rating_key, section, added_at, announced_at, status) "
                "VALUES(?, ?, ?, ?, ?)",
                [(k, s, a, now, status) for k, s, a in items],
            )
            # alte Einträge aufräumen, die Tabelle soll klein bleiben
            self.conn.execute("DELETE FROM announced WHERE announced_at < ?", (now - 180 * 86400,))
            self.conn.commit()

    # --- Verlauf für die Übersicht
    def log(self, kind: str, title: str, library: str, status: str, detail: str = "") -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO history(ts, kind, title, library, status, detail) VALUES(?, ?, ?, ?, ?, ?)",
                (int(time.time()), kind, title, library, status, detail),
            )
            self.conn.execute(
                "DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY id DESC LIMIT 500)"
            )
            self.conn.commit()

    def history(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT ts, kind, title, library, status, detail FROM history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Lücken: Zwischenspeicher (TheTVDB-Listen, letztes Ergebnis) und Ausgeblendetes
    def cache_get(self, key: str, max_age: int | None = None) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT ts, data FROM cache WHERE key=?", (key,)).fetchone()
        if not row or (max_age is not None and time.time() - row["ts"] > max_age):
            return None
        return row["data"]

    def cache_set(self, key: str, data: str) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO cache(key, ts, data) VALUES(?, ?, ?)",
                              (key, int(time.time()), data))
            self.conn.commit()

    def gap_ignored(self) -> list[str]:
        """Schlüssel „<Serie>“ oder „<Serie>:<Staffel>“ (Serie = Plex-ratingKey)."""
        with self._lock:
            return [r["key"] for r in self.conn.execute("SELECT key FROM gap_ignore ORDER BY key")]

    def gap_ignore(self, key: str, on: bool) -> None:
        with self._lock:
            self.conn.execute("INSERT OR IGNORE INTO gap_ignore(key) VALUES(?)" if on
                              else "DELETE FROM gap_ignore WHERE key=?", (key,))
            self.conn.commit()

    # --- bei Sonarr beauftragte Folgen
    def fetch_add(self, rows: list[tuple[int, str, int]]) -> None:
        now = int(time.time())
        with self._lock:
            self.conn.executemany("INSERT OR REPLACE INTO fetch(episode, show, sonarr_id, ts) VALUES(?, ?, ?, ?)",
                                  [(*r, now) for r in rows])
            self.conn.commit()

    def fetch_all(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute("SELECT episode, show, sonarr_id, ts, done FROM fetch")]

    def fetch_done(self, episodes: list[int]) -> None:
        with self._lock:
            self.conn.executemany("UPDATE fetch SET done=1 WHERE episode=?", [(e,) for e in episodes])
            self.conn.commit()

    def fetch_drop(self, episodes: list[int]) -> None:
        with self._lock:
            self.conn.executemany("DELETE FROM fetch WHERE episode=?", [(e,) for e in episodes])
            self.conn.commit()
