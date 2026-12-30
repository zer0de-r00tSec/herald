"""Lücken von selbst an Sonarr melden: einmal am Tag alles prüfen, danach melden, was sicher fehlt."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime

from .config import SettingsStore
from .db import DB
from .gaps import Gaps
from .sonarr import Fetcher, SonarrDown, SonarrError

log = logging.getLogger("herald")

EVERY = 300
DAY = 24 * 3600
RETRY = 3600
AGAIN = 3 * DAY  # ohne Fund nach so langer Zeit noch einmal suchen lassen


class Reporter:
    def __init__(self, store: SettingsStore, db: DB, gaps: Gaps, fetcher: Fetcher):
        self.store, self.db, self.gaps, self.fetcher = store, db, gaps, fetcher
        self._search_after = 0.0
        self._later: dict[int, float] = {}  # Folge → frühestens dann wieder melden
        self._failed: dict[str, tuple[float, str]] = {}  # Serie → (gilt bis, Grund)
        self._down = ""

    @property
    def error(self) -> str:
        """Für den Tab „Lücken“: Warum wurde etwas nicht gemeldet?"""
        return self._down or next((why for _, why in self._failed.values()), "")

    async def watch(self) -> None:
        while True:
            await asyncio.sleep(EVERY)
            try:
                await self.tick()
            except Exception:
                log.exception("Lücken melden: unerwarteter Fehler")

    async def tick(self, now: float | None = None) -> None:
        s, now = self.store.get(), time.time() if now is None else now
        c = s["sonarr"]
        if not (c["auto"] and c["url"] and c["key"] and s["tvdb"]["key"]):
            self._down, self._failed = "", {}
            return
        if self.gaps.progress["running"]:
            return
        if self._due(now, c["hour"]):
            self._search_after = now + RETRY  # bei einem Fehler erst in einer Stunde wieder
            log.info("Lücken: tägliche Suche")
            last = self.gaps.result()   # „keys“ fehlt in Ergebnissen von vor v0.5.0
            keys = last.get("keys") or sorted({r["library_key"] for r in last["shows"] if r.get("library_key")})
            if self.gaps.start(keys or None):
                await self.gaps.task
        await self.report(now)

    def _due(self, now: float, hour: int) -> bool:
        last, today = self.gaps.result()["ts"], datetime.fromtimestamp(now)
        if now < self._search_after:
            return False
        return not last or (today.hour >= hour and datetime.fromtimestamp(last).date() < today.date())

    def pick(self, now: float) -> list[tuple[str, list[int]]]:
        """Meldungen je Serie: erst Neues, dann was seit Tagen ohne Fund ist, jeweils Neuestes zuerst.
        Unsicheres und Ausgeblendetes bleibt außen vor."""
        c, res = self.store.get()["sonarr"], self.gaps.result()
        hidden, sent = set(res["ignored"]), self.db.fetch_all()
        known = {r["episode"] for r in sent}
        # Sonarr sucht Älteres nicht von selbst noch einmal, es achtet nur auf neu Erscheinendes
        again = {r["episode"] for r in sent if not r["done"] and now - r["ts"] >= AGAIN}
        found = [(e["aired"], r["key"], e["id"])
                 for r in res["shows"] if not r["error"] and r["tvdb_id"] and r["key"] not in hidden
                 for x in r["seasons"] if f"{r['key']}:{x['season']}" not in hidden
                 for e in x["missing"]
                 if (e["id"] not in known or e["id"] in again) and self._later.get(e["id"], 0) <= now and (e["german"] or not c["german"])]
        found.sort(key=lambda f: f[0], reverse=True)
        found.sort(key=lambda f: f[2] in again)
        if c["per_day"]:
            found = found[:max(0, c["per_day"] - sum(now - r["ts"] < DAY for r in sent))]
        out: dict[str, list[int]] = {}
        for _, key, ep in found:
            out.setdefault(key, []).append(ep)
        return list(out.items())

    async def report(self, now: float) -> None:
        self._later = {k: t for k, t in self._later.items() if t > now}
        self._failed = {k: f for k, f in self._failed.items() if f[0] > now}
        self._down = ""
        for key, ids in self.pick(now):
            try:
                await self.fetcher.search(self.gaps.result(), key, ids, auto=True)
                wait = DAY   # was Sonarr nicht kennt, steht nicht in der Auftragsliste und kommt morgen wieder dran
            except SonarrDown as e:
                self._down = str(e)
                log.warning("Lücken melden: %s", e)
                return
            except SonarrError as e:
                wait = RETRY
                self._failed[key] = (now + RETRY, str(e))
                log.warning("Lücken melden: %s", e)
            self._later.update(dict.fromkeys(ids, now + wait))
