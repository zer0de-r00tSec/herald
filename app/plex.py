"""Minimaler Plex-Client – nur was für Ankündigungen gebraucht wird."""
from __future__ import annotations

import base64
from urllib.parse import quote

import httpx

from .config import APP_NAME, VERSION

# Bibliothekstyp -> Plex-Metadatentyp, der angekündigt wird
ITEM_TYPE = {"movie": 1, "show": 4, "artist": 9}  # Film, Folge, Album


class PlexError(Exception):
    pass


class Plex:
    def __init__(self, url: str, token: str, timeout: float = 20):
        if not url or not token:
            raise PlexError("Plex-URL und Token fehlen")
        self.url = url.rstrip("/")
        # Plex läuft meist im LAN mit eigenem Zertifikat (oder http) -> keine Zertifikatsprüfung
        self.client = httpx.AsyncClient(
            base_url=self.url,
            timeout=timeout,
            verify=False,
            headers={
                "Accept": "application/json",
                "X-Plex-Token": token,
                "X-Plex-Product": APP_NAME,
                "X-Plex-Version": VERSION,
                "X-Plex-Client-Identifier": f"{APP_NAME.lower()}-announcer",
            },
        )

    async def __aenter__(self) -> "Plex":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.client.aclose()

    async def _get(self, path: str, **params) -> dict:
        try:
            r = await self.client.get(path, params=params or None)
        except httpx.HTTPError as e:
            raise PlexError(f"Plex nicht erreichbar: {e.__class__.__name__}: {e}") from e
        if r.status_code == 401:
            raise PlexError("Plex-Token ungültig (401)")
        if r.status_code >= 400:
            raise PlexError(f"Plex antwortet mit HTTP {r.status_code} auf {path}")
        try:
            return r.json().get("MediaContainer", {})
        except ValueError as e:
            raise PlexError("Plex liefert kein JSON – stimmt die URL?") from e

    async def identity(self) -> dict:
        mc = await self._get("/")
        return {"name": mc.get("friendlyName", "Plex"), "version": mc.get("version", ""),
                "machine": mc.get("machineIdentifier", "")}

    async def sections(self) -> list[dict]:
        mc = await self._get("/library/sections")
        return [
            {"key": str(d["key"]), "title": d.get("title", ""), "type": d.get("type", ""),
             "refreshing": bool(d.get("refreshing")),
             "folders": [x["path"] for x in d.get("Location") or [] if x.get("path")]}
            for d in mc.get("Directory", [])
            if d.get("type") in ITEM_TYPE
        ]

    async def recent(self, section_key: str, section_type: str, size: int = 100) -> list[dict]:
        mc = await self._get(
            f"/library/sections/{section_key}/all",
            type=ITEM_TYPE[section_type],
            sort="addedAt:desc",
            includeGuids=1,
            **{"X-Plex-Container-Start": 0, "X-Plex-Container-Size": size},
        )
        return mc.get("Metadata", [])

    async def metadata(self, rating_key: str) -> dict:
        mc = await self._get(f"/library/metadata/{rating_key}", includeGuids=1)
        items = mc.get("Metadata", [])
        return items[0] if items else {}

    async def all_leaves(self, rating_key: str) -> list[dict]:
        """Alle Folgen einer Serie bzw. Staffel."""
        mc = await self._get(f"/library/metadata/{rating_key}/allLeaves", includeGuids=1)
        return mc.get("Metadata", [])

    async def shows(self, section_key: str) -> list[dict]:
        """Alle Serien einer Bibliothek mit ihren externen IDs."""
        mc = await self._get(f"/library/sections/{section_key}/all", type=2, includeGuids=1)
        return mc.get("Metadata", [])

    async def section_episodes(self, section_key: str) -> list[dict]:
        """Alle Folgen einer Bibliothek (seitenweise, das können viele sein)."""
        out: list[dict] = []
        while True:
            mc = await self._get(f"/library/sections/{section_key}/all", type=4,
                                 **{"X-Plex-Container-Start": len(out), "X-Plex-Container-Size": 1000})
            rows = mc.get("Metadata", [])
            out += rows
            if not rows or len(out) >= int(mc.get("totalSize") or 0):
                return out

    async def browse(self, path: str) -> tuple[list[str], list[str]]:
        """Ordnerinhalt so, wie der Plex-Server ihn auf der Platte sieht: (Unterordner, Dateien)."""
        enc = quote(base64.b64encode(path.encode()).decode(), safe="=")
        mc = await self._get(f"/services/browse/{enc}", includeFiles=1)
        folders, files = [], []
        for kind, rows in mc.items():
            for r in rows if isinstance(rows, list) else []:
                if isinstance(r, dict) and r.get("path"):
                    (files if kind == "File" else folders).append(r["path"])
        return folders, files

    async def refresh(self, section_key: str, path: str = "") -> None:
        """Plex-Bibliotheksscan anstoßen, mit `path` nur für diesen Ordner."""
        try:
            r = await self.client.get(f"/library/sections/{section_key}/refresh",
                                      params={"path": path} if path else None)
        except httpx.HTTPError as e:
            raise PlexError(f"Plex nicht erreichbar: {e}") from e
        if r.status_code >= 400:
            raise PlexError(f"Scan fehlgeschlagen: HTTP {r.status_code}")

    async def image(self, path: str | None, width: int = 600, height: int = 900) -> bytes | None:
        """Poster als JPEG holen (verkleinert über den Plex-Transcoder, sonst Original)."""
        if not path:
            return None
        attempts = [
            ("/photo/:/transcode", {"url": path, "width": width, "height": height,
                                    "minSize": 1, "upscale": 1, "format": "jpeg"}),
            (path, None),
        ]
        for url, params in attempts:
            try:
                r = await self.client.get(url, params=params, headers={"Accept": "image/*"})
            except httpx.HTTPError:
                continue
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                return r.content
        return None
