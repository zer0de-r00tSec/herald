"""Aus Plex-Metadaten die Platzhalter-Werte für eine Ankündigung bauen."""
from __future__ import annotations

import os
import time
from datetime import datetime
from urllib.parse import quote

from .plex import Plex, PlexError

SUMMARY_MAX = 350
WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
MEDIA_TYPE = {"movie": "Film", "show": "Serie", "season": "Staffel", "episode": "Folge", "album": "Album"}
CHANNELS = {1: "1.0", 2: "2.0", 3: "2.1", 6: "5.1", 7: "6.1", 8: "7.1"}


# ---------------------------------------------------------------- Helfer
def short(text: str | None, limit: int = SUMMARY_MAX) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",.;:–- ") + " …"


def tags(meta: dict, key: str, n: int | None = None) -> str:
    vals = [t.get("tag", "") for t in (meta.get(key) or []) if t.get("tag")]
    return ", ".join(vals[:n] if n else vals)


def de_date(iso: str | None) -> str:
    try:
        return datetime.strptime(str(iso)[:10], "%Y-%m-%d").strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return ""


def rating(val) -> str:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return ""
    return f"{f:.1f}" if f else ""


def duration_hm(ms) -> str:
    try:
        minutes = round(int(ms) / 60000)
    except (TypeError, ValueError):
        return ""
    if not minutes:
        return ""
    h, m = divmod(minutes, 60)
    return f"{h}h {m:02d}m" if h else f"{m} min"


def duration_min(ms) -> str:
    try:
        minutes = round(int(ms) / 60000)
    except (TypeError, ValueError):
        return ""
    return str(minutes) if minutes else ""


def size(b) -> str:
    try:
        b = float(b)
    except (TypeError, ValueError):
        return ""
    if not b:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024 or unit == "TB":
            return f"{b:.1f} {unit}" if unit in ("GB", "TB") else f"{b:.0f} {unit}"
        b /= 1024
    return ""


def resolution(media: dict) -> str:
    res = str(media.get("videoResolution", "")).lower()
    return {"4k": "4K", "sd": "SD"}.get(res, f"{res}p" if res.isdigit() else res.upper())


def episode_ranges(numbers: list[int]) -> str:
    nums = sorted(set(numbers))
    parts, start, prev = [], None, None
    for n in nums + [None]:
        if start is None:
            start = prev = n
        elif n is not None and n == prev + 1:
            prev = n
        else:
            parts.append(f"E{start:02d}" if start == prev else f"E{start:02d}–E{prev:02d}")
            start = prev = n
    return ", ".join(parts)


def guids(meta: dict) -> dict:
    out = {}
    for g in meta.get("Guid") or []:
        scheme, _, val = (g.get("id") or "").partition("://")
        if val and scheme not in out:
            out[scheme] = val
    return out


def _uniq(items) -> str:
    seen = []
    for i in items:
        if i and i not in seen:
            seen.append(i)
    return ", ".join(seen)


def media_values(meta: dict, group_sizes: int | None = None) -> dict:
    media = (meta.get("Media") or [{}])[0]
    part = (media.get("Part") or [{}])[0]
    streams = part.get("Stream") or []
    video = next((s for s in streams if s.get("streamType") == 1), {})
    audios = [s for s in streams if s.get("streamType") == 2]
    subs = [s for s in streams if s.get("streamType") == 3]
    audio = next((a for a in audios if a.get("selected")), audios[0] if audios else {})

    dr = ""
    if video:
        title = (video.get("displayTitle") or "") + " " + (video.get("extendedDisplayTitle") or "")
        if video.get("DOVIPresent") or "DoVi" in title or "Dolby Vision" in title:
            dr = "Dolby Vision"
        elif "HDR10+" in title:
            dr = "HDR10+"
        elif video.get("colorTrc") == "smpte2084" or "HDR" in title:
            dr = "HDR10"
        elif video.get("colorTrc") == "arib-std-b67":
            dr = "HLG"
        else:
            dr = "SDR"

    ch = media.get("audioChannels") or audio.get("channels")
    try:
        channels = CHANNELS.get(int(ch), str(ch)) if ch else ""
    except (TypeError, ValueError):
        channels = ""
    try:
        bitrate = f"{int(media.get('bitrate')) / 1000:.1f} Mbit/s" if media.get("bitrate") else ""
    except (TypeError, ValueError):
        bitrate = ""
    fps = str(media.get("videoFrameRate") or "")
    return {
        "video_resolution": resolution(media),
        "video_codec": str(media.get("videoCodec") or "").upper(),
        "video_dynamic_range": dr,
        "video_framerate": fps.upper() if fps in ("ntsc", "pal") else fps,
        "aspect_ratio": str(media.get("aspectRatio") or ""),
        "container": str(media.get("container") or ""),
        "bitrate": bitrate,
        "audio_codec": str(media.get("audioCodec") or audio.get("codec") or "").upper(),
        "audio_channels": channels,
        "audio_language": audio.get("language") or "",
        "audio_languages": _uniq(a.get("language") for a in audios),
        "subtitle_languages": _uniq(s.get("language") for s in subs),
        "file_size": size(group_sizes if group_sizes is not None else part.get("size")),
        "file_name": os.path.basename(part.get("file") or ""),
    }


def link_values(meta: dict, kind: str) -> dict:
    g = guids(meta)
    tv = kind in ("show", "season", "episode")
    v = {"imdb_id": g.get("imdb", ""), "tmdb_id": g.get("tmdb", ""), "thetvdb_id": g.get("tvdb", ""),
         "musicbrainz_id": g.get("mbid", "")}
    v["imdb_url"] = f"https://www.imdb.com/title/{v['imdb_id']}/" if v["imdb_id"] else ""
    v["tmdb_url"] = (f"https://www.themoviedb.org/{'tv' if tv else 'movie'}/{v['tmdb_id']}"
                     if v["tmdb_id"] else "")
    v["thetvdb_url"] = (f"https://thetvdb.com/dereferrer/{'series' if tv else 'movie'}/{v['thetvdb_id']}"
                        if v["thetvdb_id"] else "")
    if v["imdb_id"]:
        v["trakt_url"] = f"https://trakt.tv/search/imdb/{v['imdb_id']}"
    elif v["tmdb_id"]:
        v["trakt_url"] = f"https://trakt.tv/search/tmdb/{v['tmdb_id']}?id_type={'show' if tv else 'movie'}"
    else:
        v["trakt_url"] = ""
    v["letterboxd_url"] = f"https://letterboxd.com/tmdb/{v['tmdb_id']}/" if v["tmdb_id"] and kind == "movie" else ""
    v["musicbrainz_url"] = (f"https://musicbrainz.org/release-group/{v['musicbrainz_id']}"
                            if v["musicbrainz_id"] else "")
    return v


def auto_links(values: dict) -> list[tuple[str, str]]:
    out = []
    for label, key in (("IMDb", "imdb_url"), ("TMDB", "tmdb_url"), ("TVDB", "thetvdb_url"),
                       ("MusicBrainz", "musicbrainz_url")):
        if values.get(key):
            out.append((label, values[key]))
    return out


def content_values(meta: dict) -> dict:
    summary = meta.get("summary") or ""
    return {
        "original_title": meta.get("originalTitle", ""),
        "sort_title": meta.get("titleSort", ""),
        "year": meta.get("year", ""),
        "release_date": de_date(meta.get("originallyAvailableAt")),
        "summary": short(summary),
        "summary_full": summary.strip(),
        "tagline": meta.get("tagline", ""),
        "studio": meta.get("studio", ""),
        "content_rating": meta.get("contentRating", ""),
        "genres": tags(meta, "Genre"),
        "genre": tags(meta, "Genre", 1),
        "directors": tags(meta, "Director"),
        "writers": tags(meta, "Writer"),
        "actors": tags(meta, "Role", 5),
        "actors_all": tags(meta, "Role"),
        "countries": tags(meta, "Country"),
        "labels": tags(meta, "Label"),
        "collections": tags(meta, "Collection"),
        "edition": meta.get("editionTitle", ""),
        "rating": rating(meta.get("audienceRating") or meta.get("rating")),
        "critic_rating": rating(meta.get("rating")),
        "audience_rating": rating(meta.get("audienceRating")),
        "user_rating": rating(meta.get("userRating") or meta.get("audienceRating") or meta.get("rating")),
    }


# ---------------------------------------------------------------- Kontext bauen
class Context:
    def __init__(self, kind: str, values: dict, poster_path: str | None):
        self.kind, self.values, self.poster_path = kind, values, poster_path


async def build_context(plex: Plex, group: list[dict], section: dict, kind: str,
                        server: dict, cache: dict | None = None) -> Context:
    """group: Plex-Einträge (Filme: 1, Alben: 1, Folgen: 1..n einer Staffel)."""
    cache = cache if cache is not None else {}

    async def meta(rk) -> dict:
        rk = str(rk or "")
        if not rk:
            return {}
        if rk not in cache:
            try:
                cache[rk] = await plex.metadata(rk)
            except PlexError:
                cache[rk] = {}
        return cache[rk]

    first = group[0]
    full = await meta(first.get("ratingKey")) or first
    now = datetime.now()
    added = int(first.get("addedAt") or 0)
    v: dict = {
        "server_name": server.get("name", ""),
        "library_name": section.get("title", ""),
        "media_type": MEDIA_TYPE.get(kind, ""),
        "date": now.strftime("%d.%m.%Y"), "time": now.strftime("%H:%M"),
        "weekday": WEEKDAYS[now.weekday()],
        "added_date": time.strftime("%d.%m.%Y", time.localtime(added)) if added else "",
        "added_time": time.strftime("%H:%M", time.localtime(added)) if added else "",
    }
    machine = server.get("machine", "")

    def plex_url(rk) -> str:
        if not machine or not rk:
            return ""
        return (f"https://app.plex.tv/desktop/#!/server/{machine}/details?key="
                + quote(f"/library/metadata/{rk}", safe=""))

    if kind == "movie":
        v.update(content_values(full))
        v.update(media_values(full))
        v.update(link_values(full, kind))
        v["title"] = full.get("title", "")
        v["duration"] = duration_min(full.get("duration"))
        v["duration_hm"] = duration_hm(full.get("duration"))
        v["plex_url"] = plex_url(full.get("ratingKey"))
        poster = full.get("thumb")

    elif kind in ("show", "season", "episode"):
        show = await meta(first.get("grandparentRatingKey"))
        season = await meta(first.get("parentRatingKey"))
        v.update(content_values(show))                      # Genres, Bewertung, Darsteller … von der Serie
        v.update(link_values(show or full, kind))
        sizes = None
        if len(group) > 1:
            fulls = [full] + [await meta(i.get("ratingKey")) or i for i in group[1:]]
            try:
                sizes = sum(int(((f.get("Media") or [{}])[0].get("Part") or [{}])[0].get("size") or 0)
                            for f in fulls)
            except (TypeError, ValueError):
                sizes = None
        v.update(media_values(full, sizes))
        season_num = int(first.get("parentIndex") or season.get("index") or 0)
        eps = [int(i.get("index") or 0) for i in group]
        single = len(group) == 1
        rng = episode_ranges(eps) if eps else ""
        v.update({
            "show_name": first.get("grandparentTitle") or show.get("title", ""),
            "show_year": show.get("year", ""),
            "show_summary": short(show.get("summary")),
            "network": show.get("studio", ""),
            "season_count": show.get("childCount", ""),
            "show_episode_count": show.get("leafCount", ""),
            "season_num": season_num, "season_num00": f"{season_num:02d}",
            "season_name": season.get("title") or first.get("parentTitle") or f"Staffel {season_num}",
            "season_episode_count": season.get("leafCount", ""),
            "episode_num": eps[0] if single else "",
            "episode_num00": f"{eps[0]:02d}" if single else rng.replace("E", ""),
            "episode_name": first.get("title", "") if single else f"{len(group)} neue Folgen",
            "episode_names": ", ".join(i.get("title", "") for i in group),
            "episode_count": len(group),
            "episode_range": rng,
            "se": f"S{season_num:02d}{rng.replace(', ', ',')}",
            "air_date": de_date(first.get("originallyAvailableAt")) if single else "",
            "duration": duration_min(full.get("duration")),
            "duration_hm": duration_hm(full.get("duration")),
        })
        if kind == "show":
            v["title"] = v["show_name"]
            v["year"] = show.get("year", "")
            v["summary"], v["summary_full"] = short(show.get("summary")), (show.get("summary") or "").strip()
            v["plex_url"] = plex_url(show.get("ratingKey") or first.get("grandparentRatingKey"))
            poster = show.get("thumb") or first.get("grandparentThumb")
        elif kind == "season":
            v["title"] = f"{v['show_name']} – {v['season_name']}"
            s_sum = season.get("summary") or show.get("summary")
            v["summary"], v["summary_full"] = short(s_sum), (s_sum or "").strip()
            v["year"] = season.get("year") or show.get("year", "")
            v["plex_url"] = plex_url(season.get("ratingKey") or first.get("parentRatingKey"))
            poster = season.get("thumb") or first.get("parentThumb") or show.get("thumb")
        else:
            v["title"] = f"{v['show_name']} – {v['se']}" + (f" – {first.get('title')}" if single else "")
            e_sum = full.get("summary") if single and full.get("summary") else (season.get("summary") or show.get("summary"))
            v["summary"], v["summary_full"] = short(e_sum), (e_sum or "").strip()
            v["year"] = full.get("year") or show.get("year", "")
            if single:
                v["directors"], v["writers"] = tags(full, "Director"), tags(full, "Writer")
                v["release_date"] = de_date(full.get("originallyAvailableAt"))
            v["plex_url"] = plex_url(full.get("ratingKey") if single else first.get("parentRatingKey"))
            poster = first.get("grandparentThumb") or show.get("thumb") or first.get("parentThumb")

    else:  # Album
        v.update(content_values(full))
        v.update(link_values(full, kind))
        v.update({
            "artist_name": full.get("parentTitle", ""), "album_name": full.get("title", ""),
            "track_count": full.get("leafCount", ""), "record_label": full.get("studio", ""),
            "title": f"{full.get('parentTitle', '')} – {full.get('title', '')}".strip(" –"),
            "plex_url": plex_url(full.get("ratingKey")),
        })
        poster = full.get("thumb")

    values = {k: ("" if val is None else str(val)) for k, val in v.items()}
    return Context(kind, values, poster)


# ---------------------------------------------------------------- Beispieldaten
def sample_context(kind: str) -> Context:
    """Erfundene Werte für die Vorschau, wenn Plex nichts Passendes liefert."""
    now = datetime.now()
    v = {
        "server_name": "Mein Plex", "library_name": {"movie": "Filme", "album": "Musik"}.get(kind, "Serien"),
        "media_type": MEDIA_TYPE.get(kind, ""), "date": now.strftime("%d.%m.%Y"), "time": now.strftime("%H:%M"),
        "weekday": WEEKDAYS[now.weekday()], "added_date": now.strftime("%d.%m.%Y"), "added_time": now.strftime("%H:%M"),
        "plex_url": "https://app.plex.tv/desktop/#!/server/beispiel/details?key=%2Flibrary%2Fmetadata%2F1",
        "rating": "8.4", "user_rating": "8.4", "critic_rating": "8.1", "audience_rating": "8.4",
        "labels": "Favorit", "collections": "",
        "video_resolution": "4K", "video_codec": "HEVC", "video_dynamic_range": "HDR10", "video_framerate": "24p",
        "aspect_ratio": "2.39", "container": "mkv", "bitrate": "18.4 Mbit/s", "audio_codec": "EAC3",
        "audio_channels": "5.1", "audio_language": "Deutsch", "audio_languages": "Deutsch, English",
        "subtitle_languages": "Deutsch, English",
    }
    if kind == "movie":
        v.update({
            "title": "Lalala – Der Film", "original_title": "Lalala: The Movie", "sort_title": "Lalala",
            "year": "2026", "release_date": "12.03.2026", "tagline": "Manche Melodien bleiben hängen.",
            "summary": "Ein Musiker verliert seine Stimme und findet sie in einem kleinen Dorf wieder, "
                       "in dem alle nur noch summen. Eine warmherzige Komödie über Mut und schiefe Töne.",
            "studio": "Beispiel Pictures", "content_rating": "FSK 6", "genres": "Komödie, Musik", "genre": "Komödie",
            "directors": "Erika Muster", "writers": "Max Beispiel", "actors": "Anna Probe, Ben Test, Clara Demo",
            "actors_all": "Anna Probe, Ben Test, Clara Demo, David Platzhalter", "countries": "Deutschland",
            "edition": "", "duration": "112", "duration_hm": "1h 52m",
            "file_size": "18.7 GB", "file_name": "Lalala.Der.Film.2026.2160p.mkv",
            "imdb_id": "tt0000001", "tmdb_id": "1",
        })
    elif kind in ("show", "season", "episode"):
        v.update({
            "show_name": "Die Lalala-Show", "show_year": "2024", "year": "2024",
            "show_summary": "Eine Band, ein Tourbus und zu viele Ideen.", "network": "Beispiel TV",
            "season_count": "3", "show_episode_count": "28", "season_num": "2", "season_num00": "02",
            "season_name": "Staffel 2", "season_episode_count": "10", "studio": "Beispiel TV",
            "content_rating": "FSK 12", "genres": "Comedy, Drama", "genre": "Comedy",
            "actors": "Anna Probe, Ben Test", "actors_all": "Anna Probe, Ben Test, Clara Demo",
            "duration": "45", "duration_hm": "45 min", "file_size": "2.1 GB",
            "file_name": "Die.Lalala.Show.S02E05.1080p.mkv", "imdb_id": "tt0000002", "tmdb_id": "2",
            "thetvdb_id": "2",
        })
        if kind == "show":
            v.update({"title": "Die Lalala-Show", "summary": v["show_summary"]})
        elif kind == "season":
            v.update({"title": "Die Lalala-Show – Staffel 2",
                      "summary": "Die Band will endlich ins Radio – und landet im Lokalfernsehen."})
        else:
            v.update({"title": "Die Lalala-Show – S02E05 – Der falsche Ton", "episode_num": "5",
                      "episode_num00": "05", "episode_name": "Der falsche Ton", "episode_names": "Der falsche Ton",
                      "episode_count": "1", "episode_range": "E05", "se": "S02E05", "air_date": "14.11.2026",
                      "directors": "Erika Muster", "writers": "Max Beispiel",
                      "summary": "Beim Soundcheck geht alles schief, was schiefgehen kann."})
    else:
        v.update({
            "title": "Die Lalalas – Summen im Regen", "artist_name": "Die Lalalas", "album_name": "Summen im Regen",
            "year": "2026", "release_date": "01.10.2026", "track_count": "12", "record_label": "Beispiel Records",
            "genres": "Indie, Pop", "genre": "Indie", "summary": "Zwölf Lieder über nasse Füße und gute Laune.",
            "musicbrainz_id": "00000000-0000-0000-0000-000000000000",
        })
        for k in ("video_resolution", "video_codec", "video_dynamic_range", "video_framerate", "aspect_ratio",
                  "bitrate", "audio_codec", "audio_channels", "audio_language", "audio_languages",
                  "subtitle_languages"):
            v[k] = ""
    v.setdefault("summary_full", v.get("summary", ""))
    v.update({k: val for k, val in link_values(_fake_guids(v), kind).items() if val})
    return Context(kind, {k: str(val) for k, val in v.items()}, None)


def _fake_guids(v: dict) -> dict:
    ids = [("imdb", v.get("imdb_id")), ("tmdb", v.get("tmdb_id")), ("tvdb", v.get("thetvdb_id")),
           ("mbid", v.get("musicbrainz_id"))]
    return {"Guid": [{"id": f"{s}://{i}"} for s, i in ids if i]}
