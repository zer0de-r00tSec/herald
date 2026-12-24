import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import gaps as mod
from app.config import SettingsStore
from app.db import DB
from app.gaps import Gaps

NAMES = {1: "Aufbruch", 2: "Sturm", 3: "Heimkehr"}


class FakePlex:
    files = [1]
    refreshed = 0
    broken = False

    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): pass

    def show(self):
        return {"ratingKey": "7", "title": "Test", "leafCount": len(self.files), "Guid": [{"id": "tvdb://100"}],
                "Location": [{"path": "/tv/Test"}]}

    async def sections(self): return [{"key": "2", "title": "TV", "type": "show", "refreshing": False, "folders": ["/tv"]}]
    async def shows(self, key): return [self.show()]
    async def metadata(self, key): return self.show()
    async def refresh(self, *a): FakePlex.refreshed += 1
    async def browse(self, path): return [], []

    async def all_leaves(self, key):
        if self.broken:
            raise mod.PlexError("kaputt")
        return [{"title": NAMES[n], "parentIndex": 1, "index": n, "Guid": [],
                 "Media": [{"Part": [{"file": f"/tv/Test/Season 01/Test - S01E0{n} - {NAMES[n]}.mkv"}]}]} for n in self.files]


class FakeTvdb:
    def __init__(self, *a): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): pass
    async def login(self): pass

    async def episodes(self, sid, lang=""):
        return [{"id": n, "name": t, "seasonNumber": 1, "number": n, "absoluteNumber": n, "aired": "2009-01-01"}
                for n, t in NAMES.items()]


class Watch(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        FakePlex.files, FakePlex.refreshed, FakePlex.broken = [1], 0, False
        for name, fake in (("Plex", FakePlex), ("Tvdb", FakeTvdb)):
            p = patch.object(mod, name, fake)
            p.start()
            self.addCleanup(p.stop)
        store = SettingsStore(Path(d.name) / "s.json")
        store.save({"tvdb": {"key": "k"}, "libraries": ["2"]})
        self.db = DB(Path(d.name) / "h.db")
        self.addCleanup(self.db.conn.close)
        self.g = Gaps(store, self.db)
        asyncio.run(self.g.run())

    def tick(self):
        asyncio.run(self.g.tick())

    def missing(self):
        return [e["id"] for s in self.g.result()["shows"][0]["seasons"] for e in s["missing"]]

    def test_new_episode_closes_gap(self):
        self.assertEqual(self.missing(), [2, 3])
        self.tick()
        self.assertEqual(self.g.rev, 0)
        FakePlex.files = [1, 2]
        self.tick()
        self.assertEqual(self.missing(), [2, 3])  # Plex liest vielleicht noch ein
        self.tick()
        self.assertEqual((self.missing(), self.g.rev, FakePlex.refreshed), ([3], 1, 0))
        self.assertFalse(self.g.progress["running"])
        self.tick()
        self.assertEqual(self.g.rev, 1)

    def test_deleted_episode_opens_gap(self):
        FakePlex.files = []
        self.tick(); self.tick()
        self.assertEqual(self.missing(), [1, 2, 3])

    def test_error_keeps_old_result(self):
        FakePlex.files, FakePlex.broken = [1, 2], True
        self.tick(); self.tick()
        self.assertEqual((self.missing(), self.g.result()["shows"][0]["error"]), ([2, 3], ""))
        FakePlex.broken = False
        self.tick(); self.tick()
        self.assertEqual(self.missing(), [3])

    def test_result_from_older_version(self):
        raw = json.loads(self.db.cache_get("gaps:result"))
        del raw["shows"][0]["leaves"]
        self.db.cache_set("gaps:result", json.dumps(raw))
        self.tick()
        FakePlex.files = [1, 2]
        self.tick(); self.tick()
        self.assertEqual(self.missing(), [3])


if __name__ == "__main__":
    unittest.main()
