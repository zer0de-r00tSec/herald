"""Vorlagen-HTML in das umwandeln, was das jeweilige Ziel versteht.

Intern ist jede Nachricht HTML. Daraus wird:
- telegram: nur die Tags, die Telegram erlaubt (<br> -> Zeilenumbruch), Kürzung nach sichtbarer Länge
- markdown: für Discord und ntfy
- plain:    reiner Text (Discord-Titel, ntfy-Titel)
"""
from __future__ import annotations

import html
from html.parser import HTMLParser

# Eingabe-Tag -> Telegram-Tag
TAGS = {
    "b": "b", "strong": "b", "i": "i", "em": "i", "u": "u", "ins": "u",
    "s": "s", "strike": "s", "del": "s", "a": "a", "code": "code", "pre": "pre",
    "blockquote": "blockquote", "tg-spoiler": "tg-spoiler", "spoiler": "tg-spoiler",
}
MD = {"b": ("**", "**"), "i": ("*", "*"), "u": ("__", "__"), "s": ("~~", "~~"),
      "code": ("`", "`"), "pre": ("```\n", "\n```"), "blockquote": ("> ", ""),
      "tg-spoiler": ("||", "||")}
BLOCK_END = {"p", "div", "li", "h1", "h2", "h3", "h4", "tr"}


def _safe_href(href: str | None) -> str:
    href = (href or "").strip()
    return href if href.lower().startswith(("http://", "https://", "tg://", "mailto:")) else ""


class _Conv(HTMLParser):
    def __init__(self, mode: str, limit: int | None = None):
        super().__init__(convert_charrefs=True)
        self.mode, self.limit = mode, limit
        self.out: list[str] = []
        self.stack: list[tuple[str, str]] = []  # (tag, schließender Text)
        self.visible = 0
        self.full = False

    # -- Text
    def _text(self, t: str) -> None:
        if self.full or not t:
            return
        if self.limit is not None and self.visible + len(t) > self.limit:
            t = t[: max(0, self.limit - self.visible - 1)].rstrip() + "…"
            self.full = True
        self.visible += len(t)
        self.out.append(html.escape(t, quote=False) if self.mode == "telegram" else t)

    def handle_data(self, data: str) -> None:
        self._text(data)

    # -- Tags
    def handle_startendtag(self, tag, attrs):
        if tag == "br":
            self._text("\n")

    def handle_starttag(self, tag, attrs):
        if self.full:
            return
        a = dict(attrs)
        if tag == "br":
            return self._text("\n")
        if tag == "li":
            return self._text("• ")
        if tag == "span" and "tg-spoiler" in (a.get("class") or ""):
            tag = "tg-spoiler"
        t = TAGS.get(tag)
        if not t or self.mode == "plain":
            if t:
                self.stack.append((tag, ""))
            return
        if self.mode == "telegram":
            if t == "a":
                href = _safe_href(a.get("href"))
                if not href:
                    self.stack.append((tag, ""))
                    return
                self.out.append(f'<a href="{html.escape(href, quote=True)}">')
            else:
                self.out.append(f"<{t}>")
            self.stack.append((tag, f"</{t}>"))
        else:  # markdown
            if t == "a":
                href = _safe_href(a.get("href"))
                self.out.append("[" if href else "")
                self.stack.append((tag, f"]({href})" if href else ""))
            else:
                open_, close = MD.get(t, ("", ""))
                self.out.append(open_)
                self.stack.append((tag, close))

    def handle_endtag(self, tag):
        if tag == "span":
            tag = next((s for s, _ in reversed(self.stack) if s in ("span", "tg-spoiler")), tag)
        if tag in BLOCK_END:
            self._text("\n")
            return
        if not any(s == tag for s, _ in self.stack):
            return
        while self.stack:
            s, close = self.stack.pop()
            self.out.append(close)
            if s == tag:
                break

    def result(self) -> str:
        self.close()
        while self.stack:
            self.out.append(self.stack.pop()[1])
        return "".join(self.out)


def _convert(src: str, mode: str, limit: int | None = None) -> str:
    c = _Conv(mode, limit)
    c.feed(src or "")
    out = c.result()
    lines = [ln.rstrip() for ln in out.split("\n")]
    text = "\n".join(lines)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def to_telegram(src: str, limit: int | None = None) -> str:
    return _convert(src, "telegram", limit)


def to_markdown(src: str) -> str:
    return _convert(src, "markdown")


def to_plain(src: str) -> str:
    return _convert(src, "plain")


def split_title(src: str) -> tuple[str, str]:
    """Erste nicht-leere Zeile als Klartext-Titel, Rest als Markdown."""
    plain = to_plain(src).split("\n")
    md = to_markdown(src).split("\n")
    for i, line in enumerate(plain):
        if line.strip():
            title = line.strip()
            rest_md = md[i + 1:] if len(md) == len(plain) else md[1:]
            return title, "\n".join(rest_md).strip()
    return "", to_markdown(src)
