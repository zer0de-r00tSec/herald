"""Die letzten Log-Zeilen im Speicher halten, damit die WebGUI sie anzeigen kann."""
from __future__ import annotations

import logging
import threading
from collections import deque

MAX_LINES = 2000


class RingHandler(logging.Handler):
    def __init__(self, size: int = MAX_LINES):
        super().__init__()
        self.lines: deque[dict] = deque(maxlen=size)
        self.seq = 0
        self._lk = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg += "\n" + logging.Formatter().formatException(record.exc_info)
        except Exception:  # Log-Fehler dürfen nichts kaputt machen
            msg = str(record.msg)
        with self._lk:
            self.seq += 1
            self.lines.append({"id": self.seq, "ts": record.created, "level": record.levelname, "msg": msg})

    def since(self, after: int = 0, limit: int = 500) -> list[dict]:
        with self._lk:
            out = [x for x in self.lines if x["id"] > after]
        return out[-limit:]

    def clear(self) -> None:
        with self._lk:
            self.lines.clear()


ring = RingHandler()


def install() -> None:
    """Puffer an den herald-Logger hängen (mehrfacher Aufruf ist harmlos)."""
    lg = logging.getLogger("herald")
    if ring not in lg.handlers:
        lg.addHandler(ring)
    if lg.level == logging.NOTSET or lg.level > logging.DEBUG:
        lg.setLevel(logging.DEBUG)  # der Puffer bekommt alles, die Konsole filtert über LOG_LEVEL
