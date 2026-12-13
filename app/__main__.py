import logging
import os

import uvicorn

from . import logbuf


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    level = logging.getLevelName(os.environ.get("LOG_LEVEL", "INFO").upper())
    for h in logging.getLogger().handlers:
        h.setLevel(level)  # Konsole nach LOG_LEVEL, die Log-Ansicht der GUI bekommt trotzdem alles
    logbuf.install()
    logging.getLogger("httpx").setLevel(logging.WARNING)  # Telegram-Token nicht ins Log
    uvicorn.run(
        "app.web:app",
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8484")),
        log_level="warning",
        proxy_headers=True,
    )


if __name__ == "__main__":
    main()
