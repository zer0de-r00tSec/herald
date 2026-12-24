"""python -m unittest discover tests"""
import unittest

from app.gaps import folder_of, show_roots, summarize
from app.match import Episode, Local, match, parse_filename, same_but_part

TITLES = ["Aufbruch", "Sturm", "Heimkehr", "Verrat", "Das Duell", "Nebel", "Der Schatz", "Feuer", "Eis", "Abschied"]


def eps(seasons=2, titles=TITLES):
    out = []
    for s in range(1, seasons + 1):
        for n, t in enumerate(titles, 1):
            a = (s - 1) * len(titles) + n
            out.append(Episode(a, s, n, a, "2009-01-01", [f"{t} {'xy'[s - 1] * 3}"], True))
    return out


def loc(e, title=None, season=None, number=None, guid=None):
    t = e.title if title is None else title
    s, n = season or e.season, number or e.number
    return Local(f"/tv/Show/Season {s:02d}/Show - S{s:02d}E{n:02d}" + (f" - {t}" if t else "") + ".mkv",
                 "", s, n, e.id if guid is None else guid)


class Parse(unittest.TestCase):
    def check(self, name, season, episodes, absolute, title):
        p = parse_filename(name)
        self.assertEqual((p.season, p.episodes, p.absolute, p.title), (season, episodes, absolute, title))

    def test_names(self):
        self.check("/TV Shows/One Piece/Season 13/One Piece - S13E05 - Rettet das Takoyaki.mkv",
                   13, [5], None, "Rettet das Takoyaki")
        self.check("X:\\TV\\A - S01E01-E03 - Eins & Zwei & Drei.mkv", 1, [1, 2, 3], None, "Eins & Zwei & Drei")
        self.check("A - S01E01E02 - Eins.mkv", 1, [1, 2], None, "Eins")
        self.check("A - S01E05-06 - Eins [1080p].mkv", 1, [5, 6], None, "Eins")
        self.check("A - S01E05 - 100 Tage.mkv", 1, [5], None, "100 Tage")
        self.check("A - 1x05 - Eins.mkv", 1, [5], None, "Eins")
        self.check("One Piece - 934 - Ein Titel - mit Strich.mkv", None, [], 934, "Ein Titel - mit Strich")
        self.check("One Piece - S25E934 - Titel.mkv", 25, [934], None, "Titel")
        self.check("Film ohne Nummer.mkv", None, [], None, "")


class Match(unittest.TestCase):
    def test_gap(self):
        e = eps()
        r = match(e, [loc(x) for x in e if x.id != 13])
        self.assertEqual(r["have"], {x.id for x in e} - {13})
        self.assertFalse(r["unsure"] or r["conflicts"] or r["unknown"])

    def test_punctuation(self):
        e = [Episode(1, 13, 5, 426, "2009-01-25", ["Rettet das Takoyaki!"], True)]
        r = match(e, [Local("One Piece - S13E05 - Rettet das Takoyaki.mkv")])
        self.assertEqual(r["have"], {1})

    def test_shifted_numbers_use_name(self):
        # alle Nummern um eins verschoben, Folge 13 fehlt wirklich – das darf nicht untergehen
        e = eps()
        r = match(e, [loc(x, number=x.number + 1, guid=x.id + 1) for x in e if x.id != 13])
        self.assertTrue(r["shifted"])
        self.assertEqual(r["have"], {x.id for x in e} - {13})
        self.assertNotIn(13, r["unsure"])

    def test_single_contradiction_is_unsure(self):
        e = eps()
        files = [loc(x) for x in e if x.id not in (4, 13)]
        files.append(loc(e[3], title=e[12].title))  # Nummer S01E04, Name von S02E03
        r = match(e, files)
        self.assertIn(13, r["have"])
        self.assertIn(4, r["unsure"])
        self.assertTrue(r["conflicts"])

    def test_same_title(self):
        e = eps()
        e[2].names = e[15].names = ["Rückblick"]
        rest = [loc(x) for x in e if x.id not in (3, 16)]
        # Nummer entscheidet unter den beiden
        r = match(e, rest + [loc(e[2])])
        self.assertIn(3, r["have"])
        self.assertNotIn(16, r["have"] | set(r["unsure"]))
        # Nummer hilft nicht: beide offen
        r = match(e, rest + [Local("Show - S09E99 - Rückblick.mkv")])
        self.assertEqual(set(r["unsure"]), {3, 16})
        # zwei Dateien, zwei Folgen: beide da
        r = match(e, rest + [Local("Show - S09E98 - Rückblick.mkv"), Local("Show - S09E99 - Rückblick.mkv")])
        self.assertTrue({3, 16} <= r["have"])

    def test_numbered_parts_never_similar(self):
        e = eps()
        e[0].names, e[1].names = ["Der lange Weg nach Hause Teil 1"], ["Der lange Weg nach Hause Teil 2"]
        r = match(e, [loc(x) for x in e if x.id != 2])
        self.assertNotIn(2, r["have"] | set(r["unsure"]))

    def test_part_suffix(self):
        # Arrow S04E08: TheTVDB „… (2)“, FileBot ohne; Teil 1 ist eine Folge von The Flash
        e = eps()
        e[7].names = ["Legenden der Vergangenheit (2)"]
        files = [loc(x) for x in e if x.id != 8]
        r = match(e, files + [loc(e[7], title="Legenden der Vergangenheit")])
        self.assertEqual((r["have"], r["unsure"]), ({x.id for x in e}, {}))
        # beide Teile in derselben Serie, nur einer vorhanden: der andere fehlt weiterhin
        e[8].names = ["Legenden der Vergangenheit (1)"]
        r = match(e, [loc(x) for x in e if x.id not in (8, 9)] + [loc(e[7], title="Legenden der Vergangenheit")])
        self.assertIn(8, r["have"])
        self.assertNotIn(9, r["have"] | set(r["unsure"]))
        self.assertTrue(same_but_part("Das Ende, Teil 2", "Das Ende"))
        self.assertFalse(same_but_part("Das Ende (1)", "Das Ende (2)") or same_but_part("Akte 2", "Akte"))

    def test_double_length_file(self):
        # Airwolf: Pilotfilm als eine Datei, TheTVDB führt zwei Teile
        def files(e, title, factor):
            out = [loc(x) for x in e if x.id not in (1, 2)] + [loc(e[0], title=title)]
            for l in out:
                l.duration = 2_800_000
            out[-1].duration = int(2_800_000 * factor)
            return out
        e = eps()
        e[0].names, e[1].names = ["Show - Pilotfilm (1)"], ["Show - Pilotfilm (2)"]
        self.assertIn(2, match(e, files(e, "Show - Pilotfilm (1)", 2))["have"])
        r = match(e, files(e, "Show - Pilotfilm (1)", 1))
        self.assertNotIn(2, r["have"] | set(r["unsure"]))
        self.assertIn(2, match(e, files(e, "Show - Pilotfilm", 0))["unsure"])  # Länge unbekannt
        e = eps()  # andere Geschichte: nur ein Verdacht
        self.assertIn(2, match(e, files(e, e[0].title, 2))["unsure"])

    def test_absolute_order_in_one_season(self):
        # FileBot „Absolute Order“: alles in Staffel 1 durchgezählt
        e = eps()
        r = match(e, [Local(f"Show - S01E{x.absolute:02d} - {x.title}.mkv") for x in e if x.id != 15])
        self.assertEqual(r["have"], {x.id for x in e} - {15})
        self.assertFalse(r["unsure"] or r["conflicts"])

    def test_other_title_is_unsure(self):
        e = eps()
        r = match(e, [loc(x) for x in e if x.id != 5] + [loc(e[4], title="Ganz anderer Name")])
        self.assertEqual(set(r["unsure"]), {5})

    def test_no_title_uses_number(self):
        e = eps()
        r = match(e, [loc(x, title="") for x in e if x.id != 5])
        self.assertEqual(r["have"], {x.id for x in e} - {5})

    def test_absolute_and_double(self):
        e = eps()
        r = match(e, [Local("Show - 12 - .mkv"), Local("Show - S02E13 - .mkv"),
                      Local("Show - S01E01-E02 - Aufbruch xxx & Sturm xxx.mkv")])
        self.assertEqual(r["have"], {1, 2, 12, 13})

    def test_unknown(self):
        self.assertEqual(match(eps(), [Local("Show - S09E99 - Nirgends.mkv")])["unknown"],
                         ["Show - S09E99 - Nirgends.mkv"])


class Summary(unittest.TestCase):
    def test_roots(self):
        f = ["/tv/Airwolf/Season 01/a.mkv", "/tv/Airwolf/Season 04/b.mkv", "/tv/lose.mkv"]
        self.assertEqual(show_roots(f, ["/tv"]), ["/tv/Airwolf"])
        self.assertEqual(show_roots(["X:\\TV\\A\\Staffel 1\\a.mkv"], ["X:\\TV"]), ["X:\\TV\\A"])

    def test_folder(self):
        two = ["/data/serien", "/data/serien-anime"]
        self.assertEqual(folder_of(["/data/serien-anime/A/a.mkv"], two), "/data/serien-anime")
        self.assertEqual(folder_of(["/data/serien/A/a.mkv"], two[:1]), "")

    def test_future_and_specials(self):
        e = [Episode(1, 1, 1, 1, "2020-01-01", ["A"]), Episode(2, 1, 2, 2, "2099-01-01", ["B"]),
             Episode(3, 1, 3, 3, "", ["C"]), Episode(4, 0, 1, None, "2020-01-01", ["D"])]
        res = match(e, [])
        self.assertEqual([len(s["missing"]) for s in summarize(e, res, False, "2026-01-01")["seasons"]], [1])
        self.assertEqual([s["season"] for s in summarize(e, res, True, "2026-01-01")["seasons"]], [0, 1])


if __name__ == "__main__":
    unittest.main()
