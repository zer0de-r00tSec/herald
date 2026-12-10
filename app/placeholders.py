"""Katalog aller Platzhalter – für die Legende in der WebGUI.

Gruppe -> [(Schlüssel, Beschreibung, Typen)]; Typen: Teilmenge von KINDS oder "*" für alle.
"""
from __future__ import annotations

KINDS = ["movie", "show", "season", "episode", "album"]
KIND_LABELS = {"movie": "Film", "show": "Neue Serie", "season": "Neue Staffel",
               "episode": "Neue Folge(n)", "album": "Album"}
TV = ["show", "season", "episode"]
VIDEO = ["movie", "show", "season", "episode"]

CATALOG: list[tuple[str, list[tuple[str, str, object]]]] = [
    ("Allgemein", [
        ("server_name", "Name des Plex-Servers", "*"),
        ("library_name", "Name der Bibliothek", "*"),
        ("media_type", "Film, Serie, Staffel, Folge, Album", "*"),
        ("title", "Titel – bei Folgen „Serie – S01E02 – Name“, bei Alben „Künstler – Album“", "*"),
        ("date", "Heutiges Datum (TT.MM.JJJJ)", "*"),
        ("time", "Aktuelle Uhrzeit (HH:MM)", "*"),
        ("weekday", "Wochentag", "*"),
        ("added_date", "Datum, an dem Plex den Eintrag hinzugefügt hat", "*"),
        ("added_time", "Uhrzeit, zu der Plex den Eintrag hinzugefügt hat", "*"),
        ("plex_url", "Link zum Eintrag in Plex Web (app.plex.tv)", "*"),
    ]),
    ("Inhalt", [
        ("original_title", "Originaltitel", ["movie", "show"]),
        ("sort_title", "Sortiertitel", ["movie", "show", "album"]),
        ("year", "Jahr", "*"),
        ("release_date", "Erscheinungsdatum (TT.MM.JJJJ)", "*"),
        ("summary", "Beschreibung, gekürzt", "*"),
        ("summary_full", "Beschreibung, vollständig", "*"),
        ("tagline", "Slogan", ["movie"]),
        ("studio", "Studio bzw. Sender", VIDEO),
        ("content_rating", "Altersfreigabe (z. B. FSK 12)", VIDEO),
        ("genres", "Genres, kommagetrennt", "*"),
        ("genre", "Erstes Genre", "*"),
        ("directors", "Regie", ["movie", "episode"]),
        ("writers", "Drehbuch", ["movie", "episode"]),
        ("actors", "Darsteller (bis zu 5)", VIDEO),
        ("actors_all", "Alle Darsteller", VIDEO),
        ("countries", "Produktionsländer", ["movie", "show"]),
        ("labels", "Plex-Labels", "*"),
        ("collections", "Plex-Sammlungen", "*"),
        ("edition", "Edition (z. B. Director's Cut)", ["movie"]),
    ]),
    ("Bewertung", [
        ("rating", "Bewertung 0–10 (Publikum, sonst Kritiker)", "*"),
        ("user_rating", "Eigene Plex-Bewertung 0–10, sonst wie {rating}", "*"),
        ("critic_rating", "Kritikerbewertung 0–10", "*"),
        ("audience_rating", "Publikumsbewertung 0–10", "*"),
    ]),
    ("Laufzeit", [
        ("duration", "Laufzeit in Minuten", VIDEO),
        ("duration_hm", "Laufzeit als „1h 52m“", VIDEO),
    ]),
    ("Serie", [
        ("show_name", "Name der Serie", TV),
        ("show_year", "Startjahr der Serie", TV),
        ("show_summary", "Beschreibung der Serie", TV),
        ("network", "Sender/Studio der Serie", TV),
        ("season_count", "Anzahl Staffeln der Serie", TV),
        ("show_episode_count", "Anzahl Folgen der Serie insgesamt", TV),
        ("season_num", "Staffelnummer (1)", ["season", "episode"]),
        ("season_num00", "Staffelnummer zweistellig (01)", ["season", "episode"]),
        ("season_name", "Name der Staffel (z. B. „Staffel 1“)", ["season", "episode"]),
        ("season_episode_count", "Anzahl Folgen der Staffel", ["season", "episode"]),
        ("episode_num", "Folgennummer (5)", ["episode"]),
        ("episode_num00", "Folgennummer zweistellig (05)", ["episode"]),
        ("episode_name", "Titel der Folge, bei mehreren „3 neue Folgen“", ["episode"]),
        ("episode_names", "Alle Folgentitel dieser Ankündigung, kommagetrennt", ["episode"]),
        ("episode_count", "Anzahl Folgen in dieser Ankündigung", ["episode"]),
        ("episode_range", "Folgen als Bereich: E01–E03, E05", ["episode"]),
        ("se", "S01E05 bzw. S01E01–E03", ["episode"]),
        ("air_date", "Erstausstrahlung der Folge (TT.MM.JJJJ)", ["episode"]),
    ]),
    ("Musik", [
        ("artist_name", "Künstler", ["album"]),
        ("album_name", "Album", ["album"]),
        ("track_count", "Anzahl Titel", ["album"]),
        ("record_label", "Label", ["album"]),
    ]),
    ("Technik", [
        ("video_resolution", "Auflösung (4K, 1080p, …)", VIDEO),
        ("video_codec", "Videocodec (HEVC, H264, AV1)", VIDEO),
        ("video_dynamic_range", "SDR, HDR10, HDR10+, Dolby Vision, HLG", VIDEO),
        ("video_framerate", "Bildrate (24p, …)", VIDEO),
        ("aspect_ratio", "Seitenverhältnis", VIDEO),
        ("container", "Container (mkv, mp4)", VIDEO),
        ("bitrate", "Gesamtbitrate (Mbit/s)", VIDEO),
        ("audio_codec", "Audiocodec der ersten Tonspur", VIDEO),
        ("audio_channels", "Kanäle der ersten Tonspur (2.0, 5.1, 7.1)", VIDEO),
        ("audio_language", "Sprache der ersten Tonspur", VIDEO),
        ("audio_languages", "Alle Tonspur-Sprachen", VIDEO),
        ("subtitle_languages", "Alle Untertitel-Sprachen", VIDEO),
        ("file_size", "Dateigröße (bei mehreren Folgen: Summe)", VIDEO),
        ("file_name", "Dateiname", VIDEO),
    ]),
    ("Links & IDs", [
        ("imdb_id", "IMDb-ID (tt…)", "*"),
        ("imdb_url", "IMDb-Link", "*"),
        ("tmdb_id", "TMDB-ID", "*"),
        ("tmdb_url", "TMDB-Link", "*"),
        ("thetvdb_id", "TVDB-ID", "*"),
        ("thetvdb_url", "TVDB-Link", "*"),
        ("trakt_url", "Trakt-Link", VIDEO),
        ("letterboxd_url", "Letterboxd-Link", ["movie"]),
        ("musicbrainz_id", "MusicBrainz-ID", ["album"]),
        ("musicbrainz_url", "MusicBrainz-Link", ["album"]),
    ]),
]

IMPORTANT = {
    "movie": ["title", "year", "summary", "genres", "rating", "duration", "video_resolution",
              "video_dynamic_range", "audio_languages", "imdb_url", "tmdb_url"],
    "show": ["show_name", "year", "summary", "genres", "rating", "season_count",
             "show_episode_count", "network", "thetvdb_url", "imdb_url"],
    "season": ["show_name", "season_num00", "season_name", "season_episode_count", "summary",
               "genres", "rating", "thetvdb_url"],
    "episode": ["show_name", "se", "season_num00", "episode_num00", "episode_name", "episode_range",
                "episode_count", "duration", "summary", "video_resolution", "air_date"],
    "album": ["artist_name", "album_name", "year", "track_count", "genres", "record_label",
              "musicbrainz_url"],
}


def catalog_json() -> list[dict]:
    return [
        {"group": g, "items": [
            {"key": k, "desc": d, "kinds": KINDS if t == "*" else t} for k, d, t in items
        ]}
        for g, items in CATALOG
    ]


ALL_KEYS = [k for _, items in CATALOG for k, _, _ in items]
