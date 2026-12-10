"""Vorlage + Werte -> interne HTML-Nachricht.

Regeln:
- {platzhalter} wird ersetzt, unbekannte/leere Platzhalter werden leer.
- Eine Zeile, deren Platzhalter ALLE leer sind, fällt komplett weg
  (z. B. „⭐ Bewertung: {rating}/10“ ohne Bewertung).
- HTML-Modus: Vorlage ist HTML, Werte werden escaped.
  Text-Modus: alles wird escaped, die erste Zeile wird fett.
"""
from __future__ import annotations

import html
import re
import string

_fmt = string.Formatter()


class _Safe(dict):
    def __missing__(self, key):
        return ""


def _root(field: str) -> str:
    return re.split(r"[.\[]", field, 1)[0]


def _clean(text: str) -> str:
    text = re.sub(r"[ \t]*\(\s*\)", "", text)                       # leere ()
    text = re.sub(r"[ \t]*·[ \t]*(?:·[ \t]*)+", " · ", text)          # doppelte Trenner
    text = re.sub(r"[ \t]*·[ \t]*$", "", text, flags=re.M)
    text = re.sub(r"^([ \t]*)·[ \t]*", r"\1", text, flags=re.M)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def render_lines(template: str, values: dict, escape) -> str:
    vals = {k: escape(v) for k, v in values.items() if v not in (None, "")}
    out = []
    for line in (template or "").replace("\r\n", "\n").split("\n"):
        try:
            fields = [f for _, f, _, _ in _fmt.parse(line) if f]
        except ValueError:
            fields = []
        if fields and all(_root(f) not in vals for f in fields):
            continue
        try:
            out.append(_fmt.vformat(line, (), _Safe(vals)))
        except (ValueError, IndexError, KeyError, AttributeError, TypeError):
            out.append(line)
    return _clean("\n".join(out))


def render(template: str, values: dict, html_mode: bool) -> str:
    if html_mode:
        return render_lines(template, values, lambda v: html.escape(str(v), quote=True))
    text = render_lines(template, values, str)
    first, _, rest = text.partition("\n")
    out = f"<b>{html.escape(first, quote=False)}</b>"
    if rest:
        out += "\n" + html.escape(rest, quote=False)
    return out
