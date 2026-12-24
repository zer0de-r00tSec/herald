"""Abgleich vorhandener Dateien mit der Folgenliste von TheTVDB (ohne Netz, ohne Datenbank).

Leitlinie: Der Folgenname im Dateinamen entscheidet, die Nummer hilft nur. Eine Folge heißt erst dann
„fehlt“, wenn nichts auf sie hindeutet. Gibt es widersprüchliche oder schwache Hinweise, heißt sie „unsicher“.
"""
from __future__ import annotations

import difflib
import statistics
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field

FUZZY = 0.88
LONG = 1.7   # ab dieser Länge (gemessen an den übrigen Folgen) steckt wohl mehr als eine Folge in der Datei

_EXT = re.compile(r"\.[A-Za-z0-9]{2,4}$")
_SE = re.compile(r"(?<![A-Za-z0-9])S(\d{1,4})[ ._]?E(\d{1,4})((?:-?E\d{1,4}|-\d{1,4}(?![\dA-Za-z]))*)", re.I)
_X = re.compile(r"(?<![A-Za-z0-9])(\d{1,2})x(\d{1,4})((?:-\d{1,4}(?![\dA-Za-z]))*)(?![A-Za-z0-9])")
_ABS = re.compile(r"\s-\s(?:E|EP|Folge\s)?(\d{1,4})(?=\s-\s|$)", re.I)
_LEAD_ABS = re.compile(r"^(\d{1,4})\s-\s(?=\S)")
_TAG = re.compile(r"\s*(\[[^\]]*\]|\{[^}]*\})\s*$")
# Teilnummer am Titelende: „(2)“, „(Teil 2)“, „, Teil 2“, „Part II“ – aber nicht „Akte 2“
_PART = re.compile(r"[\s,:–-]*(?:\(\s*(?:(?:teil|part|pt\.?)\s*)?(?:\d{1,2}|[ivx]{1,4})\s*\)"
                   r"|(?<!\w)(?:teil|part|pt\.?)\s*(?:\d{1,2}|[ivx]{1,4}))\s*$", re.I)
_GENERIC = re.compile(r"^(episode|folge|teil|tba|tbd|unknown|unbekannt)?\d*$")


def norm(s: str | None) -> str:
    """Titel vergleichbar machen: ohne Satzzeichen, Akzente, Groß/Klein. Nichtssagende Titel → leer."""
    s = (s or "").replace("ß", "ss").replace("ẞ", "ss").replace("&", " und ")
    s = unicodedata.normalize("NFKD", s).casefold()
    s = "".join(c for c in s if c.isalnum())
    return "" if _GENERIC.match(s) else s


def _numbers(s: str) -> list[str]:
    """Ziffern und römische Zahlen – „Teil 1“ und „Teil 2“ dürfen nie als ähnlich gelten."""
    return re.findall(r"\d+|\b[IVX]+\b", s or "")


def same_but_part(a: str, b: str) -> bool:
    """Gleicher Titel, nur eine Seite trägt eine Teilnummer: „Legenden“ und „Legenden (2)“."""
    pa, pb = _PART.search(a or ""), _PART.search(b or "")
    if bool(pa) == bool(pb):
        return False
    na, nb = norm(_PART.sub("", a or "")), norm(_PART.sub("", b or ""))
    return bool(na) and na == nb


_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}


def later_part(a: "Episode", b: "Episode") -> bool:
    """b setzt a fort: „Pilotfilm (1)“ und „Pilotfilm (2)“."""
    def parts(e: "Episode") -> dict[str, int]:
        out = {}
        for n in e.names:
            m = _PART.search(n)
            if m:
                num = re.search(r"(\d+|[ivx]+)\W*$", m[0].lower())[1]
                out[norm(_PART.sub("", n))] = int(num) if num.isdigit() else _ROMAN.get(num, 0)
        out.pop("", None)
        return out
    pa, pb = parts(a), parts(b)
    return any(pb[k] > pa[k] for k in pa.keys() & pb.keys())


def similar(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb or same_but_part(a, b):
        return True
    if _numbers(a) != _numbers(b):
        return False
    short, long = sorted((na, nb), key=len)
    if len(short) >= 15 and long.startswith(short):  # gekürzter Dateiname
        return True
    m = difflib.SequenceMatcher(None, na, nb, autojunk=False)
    return m.real_quick_ratio() >= FUZZY and m.quick_ratio() >= FUZZY and m.ratio() >= FUZZY


@dataclass
class Parsed:
    season: int | None = None
    episodes: list[int] = field(default_factory=list)
    absolute: int | None = None
    title: str = ""


def parse_filename(path: str) -> Parsed:
    name = _EXT.sub("", re.split(r"[\\/]", path or "")[-1])
    m = _SE.search(name) or _X.search(name)
    p = Parsed()
    if m:
        p.season, first = int(m[1]), int(m[2])
        p.episodes = [first]
        for dash, num in re.findall(r"(-?)E?(\d+)", m[3], re.I):
            n = int(num)
            if dash and 0 < n - p.episodes[-1] <= 50:
                p.episodes += range(p.episodes[-1] + 1, n + 1)
            elif not dash and n not in p.episodes:
                p.episodes.append(n)
        rest = name[m.end():]
    else:
        m = _ABS.search(name)
        if not m:
            return p
        p.absolute = int(m[1])
        rest = name[m.end():]
    rest = rest.strip(" -–_.")
    lead = _LEAD_ABS.match(rest)
    if lead and p.absolute is None:
        p.absolute = int(lead[1])
        rest = rest[lead.end():]
    while _TAG.search(rest):
        rest = _TAG.sub("", rest)
    p.title = rest.strip()
    return p


@dataclass
class Episode:
    id: int
    season: int
    number: int
    absolute: int | None
    aired: str
    names: list[str]      # deutscher Titel zuerst, dann weitere Sprachen
    german: bool = False

    @property
    def title(self) -> str:
        return self.names[0] if self.names else ""


@dataclass
class Local:
    """Eine in Plex vorhandene Folge. Doppelfolgen in einer Datei sind mehrere Einträge mit demselben Pfad."""
    path: str
    plex_title: str = ""
    plex_season: int | None = None
    plex_number: int | None = None
    tvdb_id: int | None = None
    duration: int = 0     # Millisekunden, 0 = unbekannt


@dataclass
class _Claim:
    """Eine Folge, die laut Dateiname in einer Datei steckt."""
    file: str
    season: int | None
    number: int | None
    absolute: int | None
    title: str
    guid: int | None
    duration: int = 0
    by_num: Episode | None = None
    by_guid: Episode | None = None
    names: list[Episode] = field(default_factory=list)
    hit: Episode | None = None


def _basename(path: str) -> str:
    return re.split(r"[\\/]", path or "")[-1]


def _split_title(title: str, n: int) -> list[str]:
    for sep in (" & ", " + ", " / ", ", "):
        parts = title.split(sep)
        if len(parts) == n:
            return parts
    return []


def _claims(local: list[Local], by_name: dict[str, list[Episode]]) -> list[_Claim]:
    files: dict[str, list[Local]] = defaultdict(list)
    for i, l in enumerate(local):
        files[l.path or f"?{i}"].append(l)
    out = []
    for path, items in files.items():
        p = parse_filename(path) if not path.startswith("?") else Parsed()
        name = _basename(path) if not path.startswith("?") else "(ohne Dateiname)"
        if len(p.episodes) > 1:
            guid = {l.plex_number: l.tvdb_id for l in items if l.plex_season == p.season}
            parts = [] if norm(p.title) in by_name else _split_title(p.title, len(p.episodes))
            for i, n in enumerate(p.episodes):
                out.append(_Claim(name, p.season, n, None, parts[i] if parts else "", guid.get(n)))
            continue
        # ohne Nummer im Dateinamen bleibt nur, was Plex sagt
        bare = not p.episodes and p.absolute is None
        for l in (items if bare else items[:1]):
            out.append(_Claim(name, l.plex_season if bare else p.season,
                              l.plex_number if bare else (p.episodes[0] if p.episodes else None),
                              p.absolute, p.title, l.tvdb_id, 0 if bare else l.duration))
    return out


def match(episodes: list[Episode], local: list[Local]) -> dict:
    """→ {"have": {id}, "unsure": {id: [Gründe]}, "conflicts": [...], "unknown": [...]}"""
    by_id = {e.id: e for e in episodes}
    by_num = {(e.season, e.number): e for e in episodes}
    by_abs = {e.absolute: e for e in episodes if e.absolute}
    if not by_abs:  # TheTVDB pflegt die absolute Nummer nicht überall
        regular = sorted((e for e in episodes if e.season > 0), key=lambda e: (e.season, e.number))
        by_abs = dict(enumerate(regular, 1))
    by_name: dict[str, list[Episode]] = defaultdict(list)
    for e in episodes:
        for n in {norm(n) for n in e.names} - {""}:
            by_name[n].append(e)

    claims = _claims(local, by_name)
    for c in claims:
        c.by_guid = by_id.get(c.guid) if c.guid else None
        if c.season is not None:
            c.by_num = by_num.get((c.season, c.number))
        if c.by_num is None and c.absolute:
            c.by_num = by_abs.get(c.absolute)
        elif c.by_num is None:  # absolute Zählung im Staffelschema: S25E934 oder S01E934
            e = by_abs.get(c.number)
            c.by_num = e if e and c.season in (1, e.season) else None
        c.names = by_name.get(norm(c.title), [])

    have: dict[int, set[str]] = defaultdict(set)
    unsure: dict[int, list[str]] = defaultdict(list)
    conflicts: list[dict] = []
    unknown: list[str] = []

    def take(c: _Claim, e: Episode) -> None:
        c.hit = e
        have[e.id].add(c.file)

    # 1. Name eindeutig
    for c in claims:
        if len(c.names) == 1:
            take(c, c.names[0])
    # 2. Mehrere Folgen heißen gleich: Nummer bzw. Plex-Zuordnung entscheidet unter genau diesen
    for c in claims:
        if len(c.names) > 1:
            pick = [e for e in (c.by_num, c.by_guid) if e and e in c.names]
            if pick and all(e is pick[0] for e in pick):
                take(c, pick[0])
    groups: dict[tuple, list[_Claim]] = defaultdict(list)
    for c in claims:
        if len(c.names) > 1 and not c.hit:
            groups[tuple(sorted(e.id for e in c.names))].append(c)
    for ids, cs in groups.items():
        free = [i for i in ids if i not in have]
        if free and len(cs) >= len(free):  # gleich viele Dateien wie Folgen: alle da, egal welche welche ist
            for c, i in zip(cs, free):
                take(c, by_id[i])
            for c in cs[len(free):]:
                c.hit = by_id[free[0]]
        else:
            for i in free:
                unsure[i].append(f"mehrere Folgen heißen „{cs[0].title}“, welche davon vorhanden ist, bleibt offen")

    # Weicht die Nummer nur vereinzelt vom Namen ab, ist das verdächtig. Weicht sie laufend ab, zählt
    # TheTVDB die Serie anders als die Dateien – dann sagt die Nummer nichts aus und nur der Name gilt.
    sure = [c for c in claims if c.hit]

    def shifted(attr: str) -> bool:
        seen = [c for c in sure if getattr(c, attr)]
        off = sum(getattr(c, attr) is not c.hit for c in seen)
        return off > max(3, len(seen) * 0.1)

    num_shift, guid_shift = shifted("by_num"), shifted("by_guid")

    for c in sure:
        for attr, shift, who in (("by_num", num_shift, "Nummer im Dateinamen"), ("by_guid", guid_shift, "Plex")):
            other = getattr(c, attr)
            if other is None or other is c.hit or shift:
                continue
            conflicts.append({"file": c.file, "name": _label(c.hit), "other": _label(other), "source": who})
            unsure[other.id].append(f"{who} von „{c.file}“ zeigt hierher, der Name aber auf {_label(c.hit)}")
    # Zwei verschiedene Dateien mit demselben Namen: eine davon könnte falsch benannt sein
    for eid in have:  # gleiche Nummer = nur eine zweite Fassung
        if len({(c.season, c.number, c.absolute) for c in sure if c.hit.id == eid}) < 2:
            continue
        for c in sure:
            if c.hit.id == eid and c.by_num and c.by_num is not c.hit and num_shift:
                conflicts.append({"file": c.file, "name": _label(c.hit), "other": _label(c.by_num),
                                  "source": "doppelter Name, Nummer"})
                unsure[c.by_num.id].append(f"„{c.file}“ trägt denselben Namen wie eine andere Datei")

    # 3. Name fehlt oder steht so nicht bei TheTVDB
    for c in claims:
        if c.hit or len(c.names) > 1:
            continue
        guess = ([] if num_shift else [c.by_num]) + ([] if guid_shift else [c.by_guid])
        guess = list({e.id: e for e in guess if e}.values())
        title = norm(c.title)
        if title:
            close = [e for e in guess if any(similar(c.title, n) for n in e.names)]
            if len(close) == 1:
                take(c, close[0])
                continue
            if guess and all(not norm(n) for e in guess for n in e.names) and len(guess) == 1:
                take(c, guess[0])  # TheTVDB kennt selbst noch keinen Titel
                continue
            part = [e for e in episodes if any(same_but_part(c.title, n) for n in e.names)]
            if not guess and len(part) == 1:
                take(c, part[0])  # Nummern sagen hier nichts aus, der Titel ist bis auf „(2)“ eindeutig
                continue
            near = [e for e in episodes if e.id not in have and any(similar(c.title, n) for n in e.names)]
            for e in near:
                unsure[e.id].append(f"„{c.file}“ heißt nur ähnlich")
            for e in guess:
                unsure[e.id].append(f"Nummer passt zu „{c.file}“, der Titel nicht")
            if not near and not guess:
                unknown.append(c.file)
        elif len(guess) == 1:
            take(c, guess[0])
        elif guess:
            for e in guess:
                unsure[e.id].append(f"Dateinummer und Plex widersprechen sich bei „{c.file}“")
        else:
            weak = {e.id: e for e in (c.by_num, c.by_guid) if e}
            for i in weak:
                unsure[i].append(f"nur die Nummer von „{c.file}“ passt, die Zählung weicht aber ab")
            if not weak:
                unknown.append(c.file)

    # 4. Doppelfolge in einer Datei, der Dateiname nennt aber nur die erste
    lengths = [c.duration for c in claims if c.duration]
    usual = statistics.median(lengths) if len(lengths) >= 3 else 0
    for c in claims:
        if not c.hit or c.number is None:
            continue
        ratio = c.duration / usual if usual and c.duration else 0
        if ratio >= LONG:
            for i in range(1, round(ratio)):
                e = by_num.get((c.hit.season, c.hit.number + i))
                if e is None or e.id in have:
                    break
                if later_part(c.hit, e):
                    have[e.id].add(c.file)
                else:
                    unsure[e.id].append(f"„{c.file}“ ist etwa {round(ratio)}-mal so lang wie die übrigen, "
                                        "vielleicht steckt die Folge mit drin")
        elif not ratio and not _PART.search(c.title):
            e = by_num.get((c.hit.season, c.hit.number + 1))
            if e and e.id not in have and later_part(c.hit, e):
                unsure[e.id].append(f"„{c.file}“ nennt keinen Teil, vielleicht stecken beide drin")

    return {
        "have": set(have),
        "unsure": {i: list(dict.fromkeys(r)) for i, r in unsure.items() if i not in have},
        "conflicts": conflicts,
        "unknown": sorted(set(unknown)),
        "shifted": num_shift or guid_shift,
    }


def _label(e: Episode) -> str:
    return f"S{e.season:02d}E{e.number:02d}" + (f" „{e.title}“" if e.title else "")
