"""Ziele: Discord (Webhook), Telegram (Bot), ntfy. Alle bekommen dieselbe Message."""
from __future__ import annotations

import asyncio
import base64
import html
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

COLORS = {"movie": 0xE5A00D, "episode": 0x3B82F6, "album": 0x22C55E, "test": 0x8B5CF6}


@dataclass
class Message:
    kind: str
    title: str
    body: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)
    poster: bytes | None = None
    footer: str = ""


class NotifyError(Exception):
    pass


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


class Discord:
    name = "Discord"

    def __init__(self, cfg: dict):
        self.webhook = cfg.get("webhook", "").strip()
        if not self.webhook.startswith("https://"):
            raise NotifyError("Discord: Webhook-URL fehlt oder ist ungültig")

    async def send(self, client: httpx.AsyncClient, m: Message) -> None:
        desc = m.body
        if m.links:
            desc = (desc + "\n\n" if desc else "") + " · ".join(f"[{l}]({u})" for l, u in m.links)
        embed: dict = {
            "title": _truncate(m.title, 256),
            "color": COLORS.get(m.kind, 0x999999),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        if desc:
            embed["description"] = _truncate(desc, 4000)
        if m.links:
            embed["url"] = m.links[0][1]
        if m.footer:
            embed["footer"] = {"text": _truncate(m.footer, 2048)}
        payload = {"embeds": [embed]}

        for attempt in range(2):
            if m.poster:
                embed["thumbnail"] = {"url": "attachment://poster.jpg"}
                r = await client.post(
                    self.webhook,
                    data={"payload_json": json.dumps(payload)},
                    files={"files[0]": ("poster.jpg", m.poster, "image/jpeg")},
                )
            else:
                r = await client.post(self.webhook, json=payload)
            if r.status_code == 429 and attempt == 0:
                try:
                    wait = float(r.json().get("retry_after", 2))
                except ValueError:
                    wait = 2
                await asyncio.sleep(min(wait, 30))
                continue
            if r.status_code >= 400:
                raise NotifyError(f"Discord: HTTP {r.status_code} {r.text[:200]}")
            return


class Telegram:
    name = "Telegram"

    def __init__(self, cfg: dict):
        self.token = cfg.get("token", "").strip()
        self.chat_id = cfg.get("chat_id", "").strip()
        self.thread_id = cfg.get("thread_id", "").strip()
        if not self.token or not self.chat_id:
            raise NotifyError("Telegram: Bot-Token und Chat-ID nötig")

    def _text(self, m: Message, limit: int) -> str:
        def build(body: str) -> str:
            parts = [f"<b>{html.escape(m.title)}</b>"]
            if body:
                parts.append(html.escape(body))
            if m.links:
                parts.append(" · ".join(
                    f'<a href="{html.escape(u, quote=True)}">{html.escape(l)}</a>' for l, u in m.links
                ))
            return "\n\n".join(parts)

        body = m.body
        text = build(body)
        while len(text) > limit and body:
            body = _truncate(body, max(0, len(body) - (len(text) - limit) - 1))
            if body == "…":
                body = ""
            text = build(body)
        return text[:limit]

    async def send(self, client: httpx.AsyncClient, m: Message) -> None:
        base = f"https://api.telegram.org/bot{self.token}"
        common = {"chat_id": self.chat_id, "parse_mode": "HTML"}
        if self.thread_id:
            common["message_thread_id"] = self.thread_id
        if m.poster:
            r = await client.post(
                f"{base}/sendPhoto",
                data={**common, "caption": self._text(m, 1024)},
                files={"photo": ("poster.jpg", m.poster, "image/jpeg")},
            )
        else:
            r = await client.post(
                f"{base}/sendMessage",
                json={**common, "text": self._text(m, 4096), "disable_web_page_preview": True},
            )
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400 or not data.get("ok"):
            raise NotifyError(f"Telegram: {data.get('description') or f'HTTP {r.status_code}'}")


def _rfc2047(value: str) -> str:
    """ntfy versteht UTF-8 in Headern nur so kodiert."""
    try:
        value.encode("ascii")
        if "\n" not in value:
            return value
    except UnicodeEncodeError:
        pass
    return "=?UTF-8?B?" + base64.b64encode(value.encode("utf-8")).decode() + "?="


class Ntfy:
    name = "ntfy"

    def __init__(self, cfg: dict):
        self.server = (cfg.get("url") or "https://ntfy.sh").strip().rstrip("/")
        self.topic = cfg.get("topic", "").strip()
        self.token = cfg.get("token", "").strip()
        if not self.topic:
            raise NotifyError("ntfy: Topic fehlt")

    async def send(self, client: httpx.AsyncClient, m: Message) -> None:
        body = m.body
        if m.links:
            body = (body + "\n\n" if body else "") + " · ".join(f"[{l}]({u})" for l, u in m.links)
        auth = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        if m.poster:
            headers = {
                **auth,
                "Title": _rfc2047(m.title),
                "Message": _rfc2047(_truncate(body, 3000) or m.title),
                "Filename": "poster.jpg",
                "Markdown": "yes",
            }
            if m.links:
                headers["Click"] = m.links[0][1]
            r = await client.put(f"{self.server}/{self.topic}", content=m.poster, headers=headers)
        else:
            payload = {"topic": self.topic, "title": m.title, "message": body or m.title, "markdown": True}
            if m.links:
                payload["click"] = m.links[0][1]
            r = await client.post(self.server, json=payload, headers=auth)
        if r.status_code >= 400:
            raise NotifyError(f"ntfy: HTTP {r.status_code} {r.text[:200]}")


NOTIFIERS = {"discord": Discord, "telegram": Telegram, "ntfy": Ntfy}


def build_targets(cfg: dict) -> tuple[list, list[str]]:
    """Aktive Ziele bauen. Gibt (ziele, konfigurationsfehler) zurück."""
    targets, errors = [], []
    for key, cls in NOTIFIERS.items():
        c = cfg.get(key, {})
        if not c.get("enabled"):
            continue
        try:
            targets.append(cls(c))
        except NotifyError as e:
            errors.append(str(e))
    return targets, errors


async def send_all(targets: list, m: Message, client: httpx.AsyncClient | None = None) -> dict[str, str | None]:
    """An alle Ziele senden. Ergebnis: {Name: None bei Erfolg, sonst Fehlertext}."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=30)
    try:
        async def one(t):
            try:
                await t.send(client, m)
                return t.name, None
            except NotifyError as e:
                return t.name, str(e)
            except httpx.HTTPError as e:
                return t.name, f"{t.name}: {e.__class__.__name__}: {e}"

        return dict(await asyncio.gather(*(one(t) for t in targets)))
    finally:
        if own:
            await client.aclose()
