import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
from test_sonarr import FakeSonarr

from app import sonarr as mod
from app.config import SettingsStore
from app.db import DB
from app.gaps import Gaps
from app.reporter import AGAIN, DAY, RETRY, Reporter
from app.sonarr import Fetcher


def ep(i, aired, german=True):
    return {"id": i, "number": i % 10, "aired": aired, "german": german}


NOON = datetime(2026, 12, 25, 12).timestamp()


class Report(unittest.TestCase):
    def setUp(self):
        mod.POLL = 0
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.store = SettingsStore(Path(d.name) / "s.json")
        self.db = DB(Path(d.name) / "h.db")
        self.addCleanup(self.db.conn.close)
        self.fake = FakeSonarr()
        self.gaps = Gaps(self.store, self.db)
        self.runs = []

        async def run(libraries=None, fresh=False):
            self.runs.append(libraries)
        self.gaps.run = run
        self.r = Reporter(self.store, self.db, self.gaps, Fetcher(self.store, self.db, httpx.MockTransport(self.fake)))
        self.settings()
        self.result()

    def settings(self, **kw):
        self.store.save({"tvdb": {"key": "k"}, "sonarr": {"url": "http://s", "key": "k", "auto": True, **kw}})

    def result(self, ts=NOON):
        self.db.cache_set("gaps:result", json.dumps({"ts": ts, "libraries": ["Serien"], "keys": ["2"], "shows": [
            {"key": "7", "title": "Test", "tvdb_id": "100", "library": "Serien", "error": "", "seasons": [
                {"season": 1, "total": 3, "have": 1, "missing": [ep(11, "2009-01-01")], "unsure": [ep(12, "2009-01-02")]},
                {"season": 2, "total": 2, "have": 0, "missing": [ep(21, "2010-01-01"), ep(22, "2010-01-02", False)],
                 "unsure": []}]}]}))

    def tick(self, now=NOON):
        asyncio.run(self.r.tick(now))

    def sent(self):
        return {r["episode"] for r in self.db.fetch_all()}

    def test_off_by_default(self):
        self.settings(auto=False)
        self.tick()
        self.assertEqual((self.sent(), self.fake.commands, self.runs), (set(), [], []))

    def test_reports_missing_once(self):
        self.tick()
        self.assertEqual(self.sent(), {11, 21, 22})
        n = len(self.fake.commands)
        self.tick(NOON + 300)
        self.assertEqual(len(self.fake.commands), n)

    def test_searches_again_after_days_without_find(self):
        self.tick()
        self.fake.commands.clear()
        start = max(r["ts"] for r in self.db.fetch_all())
        self.db.fetch_done([11])
        self.assertEqual(self.r.pick(start + AGAIN - 60), [])
        self.assertEqual(self.r.pick(start + AGAIN + 60), [("7", [22, 21])])

    def test_no_indexer_sends_nothing(self):
        self.fake.indexers = []
        self.tick()
        self.assertEqual(self.sent(), set())
        self.assertIn("kein Indexer", self.r.error)

    def test_daily_run_with_result_from_older_version(self):
        raw = json.loads(self.db.cache_get("gaps:result"))
        del raw["keys"]
        raw["shows"][0]["library_key"] = "5"
        self.db.cache_set("gaps:result", json.dumps(raw))
        self.tick(NOON + DAY)
        self.assertEqual(self.runs, [["5"]])

    def test_limit_takes_newest_first(self):
        self.settings(per_day=1)
        self.tick()
        self.assertEqual(self.sent(), {22})
        self.assertEqual(self.r.pick(NOON), [])

    def test_hidden_and_german(self):
        self.settings(german=True)
        self.db.gap_ignore("7:1", True)
        self.tick()
        self.assertEqual(self.sent(), {21})

    def test_series_elsewhere_is_refused(self):
        self.fake.add_series("/tv/Test")
        self.tick()
        self.assertEqual((self.sent(), self.fake.commands), (set(), []))
        self.assertIn("/tv/Test", self.r.error)
        self.fake.series[0]["path"] = "/zwischen/Test"
        self.tick(NOON + RETRY + 1)
        self.assertEqual((self.sent(), self.r.error), ({11, 21, 22}, ""))

    def test_daily_run(self):
        self.tick()
        self.assertEqual(self.runs, [])          # heute schon geprüft
        self.tick(NOON + DAY - 8 * 3600)         # nächster Tag, 4 Uhr
        self.assertEqual(self.runs, [])
        self.tick(NOON + DAY - 6 * 3600)
        self.assertEqual(self.runs, [["2"]])
        self.tick(NOON + DAY - 6 * 3600 + 300)   # Suche lieferte nichts Neues: nicht alle fünf Minuten
        self.assertEqual(len(self.runs), 1)

    def test_down(self):
        self.settings(key="falsch")
        self.tick()
        self.assertIn("API-Key", self.r.error)
        self.settings()
        self.tick(NOON + 300)
        self.assertEqual((self.r.error, self.sent()), ("", {11, 21, 22}))

    def test_locked_indexers(self):
        self.fake.health = [{"source": "IndexerStatusCheck", "type": "error", "message": "All indexers are unavailable"}]
        self.tick()
        self.assertEqual((self.sent(), self.fake.commands), (set(), []))
        self.assertIn("gesperrt", self.r.error)
        self.fake.health[0]["type"] = "warning"    # nur einer gesperrt: die anderen suchen weiter
        self.tick(NOON + 300)
        self.assertEqual((self.r.error, self.sent()), ("", {11, 21, 22}))


if __name__ == "__main__":
    unittest.main()
