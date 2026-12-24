"""TheTVDB v4 – nur lesen: Folgenliste einer Serie mit Titeln je Sprache."""
from __future__ import annotations

import asyncio

import httpx

BASE = "https://api4.thetvdb.com/v4"
MAX_PAGES = 50
_tokens: dict[tuple[str, str, str], str] = {}  # Anmeldung gilt einen Monat, daher über Läufe hinweg merken


class TvdbError(Exception):
    """fatal=True: betrifft jede Serie (Schlüssel, Netz), der Lauf kann abbrechen."""

    def __init__(self, msg: str, fatal: bool = False):
        super().__init__(msg)
        self.fatal = fatal


class Tvdb:
    def __init__(self, key: str, pin: str = "", base: str = BASE):
        if not key:
            raise TvdbError("TheTVDB-API-Key fehlt (Einstellungen)", fatal=True)
        self.key, self.pin, self.base = key.strip(), pin.strip(), base
        self.client = httpx.AsyncClient(timeout=30)
        self._login_lock = asyncio.Lock()

    async def __aenter__(self) -> "Tvdb":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.client.aclose()

    async def _token(self, stale: str | None = None) -> str:
        cache_key = (self.base, self.key, self.pin)
        async with self._login_lock:
            tok = _tokens.get(cache_key)
            if tok and tok != stale:
                return tok
            body = {"apikey": self.key, **({"pin": self.pin} if self.pin else {})}
            try:
                r = await self.client.post(f"{self.base}/login", json=body)
            except httpx.HTTPError as e:
                raise TvdbError(f"TheTVDB nicht erreichbar: {e.__class__.__name__}", fatal=True) from e
            if r.status_code in (400, 401, 403):
                raise TvdbError("TheTVDB lehnt die Anmeldung ab – API-Key (und ggf. PIN) prüfen", fatal=True)
            try:
                tok = r.json()["data"]["token"]
            except (ValueError, KeyError, TypeError) as e:
                raise TvdbError(f"TheTVDB-Anmeldung: unerwartete Antwort (HTTP {r.status_code})", fatal=True) from e
            _tokens[cache_key] = tok
            return tok

    async def login(self) -> None:
        await self._token()

    async def _get(self, path: str, **params) -> dict:
        tok = await self._token()
        for attempt in range(4):
            try:
                r = await self.client.get(self.base + path, params=params,
                                          headers={"Authorization": f"Bearer {tok}"})
            except httpx.HTTPError as e:
                if attempt == 3:
                    raise TvdbError(f"TheTVDB nicht erreichbar: {e.__class__.__name__}") from e
                await asyncio.sleep(2 ** attempt)
                continue
            if r.status_code == 401 and attempt == 0:
                tok = await self._token(stale=tok)
                continue
            if (r.status_code == 429 or r.status_code >= 500) and attempt < 3:
                await asyncio.sleep(2 ** attempt)
                continue
            if r.status_code == 404:
                raise TvdbError("Serie bei TheTVDB nicht gefunden")
            if r.status_code >= 400:
                raise TvdbError(f"TheTVDB antwortet mit HTTP {r.status_code}")
            try:
                return r.json()
            except ValueError as e:
                raise TvdbError("TheTVDB liefert kein JSON") from e
        raise TvdbError("TheTVDB antwortet nicht")

    async def episodes(self, series_id: str, lang: str = "") -> list[dict]:
        """Alle Folgen in Ausstrahlungsreihenfolge; mit `lang` tragen sie den übersetzten Titel (sonst leer)."""
        path = f"/series/{series_id}/episodes/official" + (f"/{lang}" if lang else "")
        out: list[dict] = []
        for page in range(MAX_PAGES):
            d = await self._get(path, page=page)
            data = d.get("data") or {}
            out += data.get("episodes") or []
            if not (d.get("links") or {}).get("next"):
                return out
        raise TvdbError("TheTVDB liefert zu viele Seiten")  # nie mit halber Liste vergleichen
