import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from app import sonarr as mod
from app.config import SettingsStore
from app.db import DB
from app.sonarr import Fetcher, SonarrError


class FakeSonarr:
    """Kennt Serie 100 bei TheTVDB: S1 mit E1–E3 (IDs 11–13), S2 mit E1–E2 (21, 22). Sonarr-ID = TheTVDB-ID + 1000."""

    def __init__(self):
        self.series, self.eps, self.queue, self.commands = [], {}, [], []
        self.refresh_left = 0
        self.roots = ["/zwischen"]
        self.health: list = []
        self.indexers = [{"enableAutomaticSearch": True, "supportsSearch": True, "protocol": "usenet"}]
        self.clients = [{"enable": True, "protocol": "usenet"}]
        self.releases = []
        self.files: list = []
        self.disk = {"/zwischen/Test/": {"files": [{"name": "a.mkv"}]}, "/zwischen/": {"directories": [{"name": "Test"}]}}
        self.collected: set = set()  # Dateien, die weg sind, was Sonarr erst beim Scan merkt

    def add_series(self, path):
        self.series.append({"id": 1, "tvdbId": 100, "title": "Test", "path": path, "monitored": False})
        self.eps = {t + 1000: {"id": t + 1000, "tvdbId": t, "seriesId": 1, "episodeFileId": 9, "seasonNumber": t // 10, "hasFile": False, "monitored": False}
                    for t in (11, 12, 13, 21, 22)}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        p, m = req.url.path.removeprefix("/api/v3"), req.method
        body = json.loads(req.content) if req.content else None
        if req.headers.get("x-api-key") != "k":
            return httpx.Response(401)
        ok = lambda d: httpx.Response(200, json=d)
        if p == "/system/status":
            return ok({"appName": "Sonarr", "version": "4"})
        if p == "/rootfolder":
            return ok([{"path": r} for r in self.roots])
        if p == "/qualityprofile":
            return ok([{"id": 4, "name": "HD"}])
        if p in ("/indexer", "/downloadclient", "/health"):
            return ok({"/indexer": self.indexers, "/downloadclient": self.clients, "/health": self.health}[p])
        if p == "/release":
            return ok(self.releases)
        if p == "/series/editor":
            self.series[0]["monitored"] = body["monitored"]
            return httpx.Response(202, json=[])
        if p == "/series/lookup":
            return ok([{"tvdbId": 100, "title": "Test", "genres": ["Anime"], "seasons": [{"seasonNumber": 1, "monitored": True}]}])
        if p == "/series" and m == "GET":
            return ok(self.series)
        if p == "/series":
            self.posted = body
            self.refresh_left = 2
            self.add_series(body["rootFolderPath"] + "/Test")
            return httpx.Response(201, json=self.series[0])
        if p == "/command" and m == "GET":
            self.refresh_left -= 1
            return ok([{"name": "RefreshSeries", "status": "started" if self.refresh_left > 0 else "completed"}])
        if p == "/command/5":
            for i in self.collected:
                self.eps[i]["hasFile"] = False
            return ok({"id": 5, "status": "completed"})
        if p == "/command":
            if body["name"] == "RescanSeries":
                self.rescans = getattr(self, "rescans", 0) + 1
                return httpx.Response(201, json={"id": 5, "status": "queued"})
            self.commands.append(body)
            return httpx.Response(201, json={})
        if p == "/episode/monitor":
            for i in body["episodeIds"]:
                self.eps[i]["monitored"] = body["monitored"]
            return httpx.Response(202, json=[])
        if p == "/episode":
            ids = req.url.params.get_list("episodeIds")
            return ok([e for i, e in self.eps.items() if not ids or str(i) in ids])
        if p == "/filesystem":
            return ok(self.disk.get(req.url.params["path"], {"files": [], "directories": []}))
        if p == "/episodefile":
            return ok([{"id": 9, "path": "/zwischen/Test/a.mkv"}])
        if p == "/manualimport":
            return ok(self.files)
        if p == "/queue/details":
            return ok(self.queue)
        return httpx.Response(404)


def ep(i):
    return {"id": i, "number": i % 10}


RESULT = {"shows": [{"key": "7", "title": "Test", "tvdb_id": "100", "seasons": [
    {"season": 1, "total": 3, "have": 1, "missing": [ep(11)], "unsure": [ep(12)]},
    {"season": 2, "total": 2, "have": 0, "missing": [ep(21), ep(22)], "unsure": []}]}]}


class Search(unittest.TestCase):
    def setUp(self):
        mod.POLL = 0
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.fake = FakeSonarr()
        store = SettingsStore(Path(self.dir.name) / "s.json")
        store.save({"sonarr": {"url": "http://s", "key": "k", "root": "/zwischen", "profile": 4}})
        self.db = DB(Path(self.dir.name) / "h.db")
        self.addCleanup(self.db.conn.close)
        self.f = Fetcher(store, self.db, httpx.MockTransport(self.fake))

    def search(self, *ids):
        return asyncio.run(self.f.search(RESULT, "7", list(ids)))

    def on(self):
        return {e["tvdbId"] for e in self.fake.eps.values() if e["monitored"]}

    def test_import_when_only_the_id_matched(self):
        self.search(11)
        stuck = {"episodeId": 1011, "seriesId": 1, "downloadId": "d1", "title": "Anders.S01E01", "status": "completed",
                 "trackedDownloadState": "importBlocked", "trackedDownloadStatus": "warning", "statusMessages": [
                     {"messages": ["Found matching series via grab history, but release was matched to series by ID."]}]}
        good = {"path": "/dl/a.mkv", "series": {"id": 1}, "episodes": [{"id": 1011}], "rejections": [], "quality": {"q": 1}}

        def run(q, files):
            self.fake.queue, self.fake.files, self.fake.commands = [q], files, []
            self.f._adopted.clear()
            asyncio.run(self.f.adopt())
            return self.fake.commands
        sent, = run(stuck, [good])
        self.assertEqual((sent["name"], sent["files"]), ("ManualImport", [
            {"path": "/dl/a.mkv", "quality": {"q": 1}, "seriesId": 1, "episodeIds": [1011], "downloadId": "d1"}]))
        asyncio.run(self.f.adopt())
        self.assertEqual(len(self.fake.commands), 1)                                    # nicht sofort noch einmal
        self.assertEqual(asyncio.run(self.f.orders())[11]["text"], "wird importiert")
        self.fake.queue = [{**stuck, "downloadId": "d2"}]                               # dieselbe Folge neu geladen
        asyncio.run(self.f.adopt())
        self.assertEqual(len(self.fake.commands), 2)
        for _ in range(5):
            self.f._adopted["d2"]["at"] = 0
            asyncio.run(self.f.adopt())
        self.assertEqual(len(self.fake.commands), 4)                                    # höchstens drei Versuche
        self.assertEqual(asyncio.run(self.f.orders())[11]["text"], "hängt")
        self.assertEqual(run(stuck, [{**good, "episodes": [{"id": 1012}]}]), [])        # andere Folge
        self.assertEqual(run(stuck, [{**good, "rejections": [{"reason": "Sample"}]}]), [])
        o = asyncio.run(self.f.orders())[11]
        self.assertEqual((o["text"], "Sample" in o["why"]), ("hängt", True))
        self.assertEqual(run(stuck, [good, good]), [])
        self.assertEqual(run({**stuck, "episodeId": 1012}, [good]), [])                 # nicht von Herald beauftragt
        self.assertEqual(run({**stuck, "statusMessages": [{"messages": ["No files found"]}]}, [good]), [])

    def test_new_series_loads_nothing_by_itself(self):
        self.search(11)
        p = self.fake.posted
        self.assertEqual((p["rootFolderPath"], p["qualityProfileId"], p["seriesType"]), ("/zwischen", 4, "anime"))
        self.assertEqual(p["addOptions"], {"monitor": "none", "searchForMissingEpisodes": False, "searchForCutoffUnmetEpisodes": False})
        self.assertFalse(any(s["monitored"] for s in p["seasons"]))
        self.assertEqual(self.fake.commands, [{"name": "EpisodeSearch", "episodeIds": [1011]}])
        self.assertEqual(self.on(), {11})
        self.assertTrue(self.fake.series[0]["monitored"])  # sonst lädt Sonarr spätere Funde nie

    def test_only_missing_goes_out(self):
        self.search(11, 12, 13)  # 12 unsicher, 13 vorhanden
        self.assertEqual(self.fake.commands, [{"name": "EpisodeSearch", "episodeIds": [1011]}])
        with self.assertRaises(SonarrError):
            self.search(12)

    def test_whole_season_as_pack(self):
        self.search(21, 22)
        self.assertEqual(self.fake.commands, [{"name": "SeasonSearch", "seriesId": 1, "seasonNumber": 2}])

    def test_part_of_missing_season_stays_single(self):
        self.search(21)
        self.assertEqual(self.fake.commands, [{"name": "EpisodeSearch", "episodeIds": [1021]}])

    def test_no_second_download(self):
        self.fake.add_series("/tv/Test")
        self.fake.eps[1021]["hasFile"] = True
        self.fake.queue = [{"episodeId": 1022}]
        msg = self.search(21, 22)
        self.assertEqual(self.fake.commands, [])
        self.assertIn("/tv/Test", msg)
        self.assertEqual(self.db.fetch_all(), [])

    def test_season_with_file_never_as_pack(self):
        self.fake.add_series("/zwischen/Test")
        self.fake.eps[1021]["hasFile"] = True
        self.search(21, 22)
        self.assertEqual(self.fake.commands, [{"name": "EpisodeSearch", "episodeIds": [1022]}])

    def test_orders_and_unmonitor_when_done(self):
        self.search(21, 22)
        self.fake.queue = [{"episodeId": 1021, "size": 200, "sizeleft": 50}]
        o = asyncio.run(self.f.orders())
        self.assertEqual((o[21]["text"], o[22]["text"]), ("lädt 75 %", "gesucht"))
        self.fake.queue = []
        self.fake.eps[1021]["hasFile"] = True
        self.assertEqual(asyncio.run(self.f.orders())[21]["state"], "done")
        self.assertEqual(self.on(), {22})
        self.fake.eps[1021]["hasFile"] = False  # verschoben
        self.assertEqual(asyncio.run(self.f.orders())[21]["state"], "moved")
        self.assertEqual(self.on(), {22})

    def test_collected_file_can_be_searched_again(self):
        self.search(21)
        self.fake.eps[1021]["hasFile"] = True
        self.assertEqual(asyncio.run(self.f.orders())[21]["state"], "done")
        self.assertIn("/zwischen/Test/a.mkv", self.check(21)[-1]["text"])
        self.assertIn("/zwischen/Test/a.mkv", self.search(21))
        asyncio.run(self.f.collected("andere"))
        asyncio.run(self.f.collected())
        self.assertEqual(asyncio.run(self.f.orders())[21]["state"], "done")   # Datei ist wirklich noch da
        self.fake.collected = {1021}
        self.assertIn("schon abgeholt", self.check(21)[-2]["text"])
        self.assertIn("schon abgeholt", self.check(21)[-2]["text"])           # auch wenn Sonarr es schon weiß
        self.fake.eps[1021]["hasFile"] = True
        asyncio.run(self.f.collected())
        self.assertEqual(asyncio.run(self.f.orders())[21]["state"], "moved")
        n = self.fake.rescans
        asyncio.run(self.f.collected())
        self.assertEqual(self.fake.rescans, n)                                # nichts mehr nachzusehen
        self.fake.eps[1021]["hasFile"] = True
        self.fake.commands = []
        self.search(21)
        self.assertEqual(self.fake.commands, [{"name": "EpisodeSearch", "episodeIds": [1021]}])
        self.assertEqual(self.db.fetch_all()[0]["done"], 0)

    def test_empty_root_keeps_ghost_files(self):
        self.search(21)
        self.fake.eps[1021]["hasFile"] = True
        self.fake.commands = []
        self.fake.disk = {"/zwischen/": {"directories": [{"name": "Andere"}]}}
        self.assertIn("Refresh & Scan", self.check(21)[-1]["text"])
        self.fake.disk = {}
        last = self.check(21)[-1]
        self.assertEqual((last["ok"], "/zwischen/platzhalter.txt" in last["text"]), (False, True))
        with self.assertRaisesRegex(SonarrError, "ganz leer"):
            self.search(21)
        self.assertEqual(self.fake.commands, [])

    def test_series_switched_off_by_hand_stays_off(self):
        self.fake.add_series("/zwischen/Test")
        self.fake.eps[1013]["monitored"] = True
        self.search(11)
        self.assertFalse(self.fake.series[0]["monitored"])

    def test_folder_named_like_library(self):
        roots = ["/eingang/Dokus/", "/eingang/Serien/"]
        self.assertEqual(mod.choose_root(roots, "", "Dokus"), roots[0])
        self.assertEqual(mod.choose_root(roots, "", "TV-Serien"), roots[1])
        self.assertEqual(mod.choose_root(["/x"], "", "Egal"), "/x")
        self.assertEqual(mod.choose_root(roots, "/fest", "Dokus"), "/fest")
        with self.assertRaises(mod.SonarrDown):
            mod.choose_root(["/a", "/b"], "", "Egal")

    def test_settle_forgets_what_plex_has(self):
        self.search(21, 22)
        got = copy.deepcopy(RESULT)
        got["shows"][0]["seasons"][1]["missing"] = [ep(22)]  # 21 kam auf anderem Weg
        asyncio.run(self.f.settle(got))
        self.assertEqual((self.on(), [r["episode"] for r in self.db.fetch_all()]), ({22}, [22]))
        got["shows"][0].update(error="kaputt", seasons=[])   # nicht prüfbar heißt nicht vorhanden
        asyncio.run(self.f.settle(got))
        self.assertEqual(self.on(), {22})

    def test_nothing_is_marked_without_indexer_or_downloader(self):
        for attr, value, text in (("indexers", [], "Settings → Apps"),
                                  ("indexers", [{"enableAutomaticSearch": False}], "automatische Suche"),
                                  ("clients", [{"enable": False}], "kein Downloader aktiv"),
                                  ("clients", [{"enable": True, "protocol": "torrent"}], "passen nicht")):
            old = getattr(self.fake, attr)
            setattr(self.fake, attr, value)
            with self.assertRaisesRegex(mod.SonarrDown, text):
                self.search(11)
            setattr(self.fake, attr, old)
        self.assertEqual((self.db.fetch_all(), self.fake.series, self.fake.commands), ([], [], []))

    def check(self, episode=0):
        return asyncio.run(self.f.check(RESULT, "7" if episode else "", episode))

    def test_check_changes_nothing(self):
        steps = self.check(11)
        self.assertIn("noch nicht angelegt", steps[-1]["text"])
        self.assertEqual((self.fake.series, self.fake.commands), ([], []))

    def test_check_explains_rejections(self):
        self.search(11)
        self.assertIn("Kein Indexer liefert", self.check(11)[-1]["text"])
        self.fake.releases = [{"rejected": True, "rejections": ["Sprache"]}, {"rejected": True, "rejections": ["Sprache"]}]
        last = self.check(11)[-1]
        self.assertEqual((last["ok"], "Sprache (2×)" in last["text"]), (False, True))
        self.fake.releases.append({"rejected": False})
        self.assertTrue(self.check(11)[-1]["ok"])
        self.fake.queue = [{"episodeId": 1011, "trackedDownloadStatus": "warning", "statusMessages": [{"messages": ["Pfad fehlt"]}]}]
        self.assertIn("Pfad fehlt", self.check(11)[-1]["text"])

    def test_check_stops_when_down(self):
        self.f.store.save({"sonarr": {"url": "http://s", "key": "x"}})
        self.assertEqual([s["ok"] for s in self.check()], [False])

    def test_reason_for_no_connection(self):
        async def go(url):
            async with mod.Sonarr(url, "k") as s:
                await s.call("GET", "/x")
        with self.assertRaisesRegex(mod.SonarrDown, "läuft der Container"):
            asyncio.run(go("http://127.0.0.1:9"))

    def test_bad_key(self):
        self.f.store.save({"sonarr": {"url": "http://s", "key": "x"}})
        with self.assertRaisesRegex(SonarrError, "API-Key"):
            self.search(11)


if __name__ == "__main__":
    unittest.main()
