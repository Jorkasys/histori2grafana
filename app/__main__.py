"""Запуск: python -m app"""

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

import uvicorn

from .config import Settings
from .main import create_app


def main() -> None:
    settings = Settings.from_env()
    logging.basicConfig(level=settings.log_level,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    if location := os.environ.get("H2G_LOG_DIR"):
        path = Path(location)
        path.mkdir(parents=True, exist_ok=True)
        for logger, name in [(logging.getLogger(), "application"), (logging.getLogger("sync"), "copy")]:
            handler = RotatingFileHandler(path / f"{name}.log", maxBytes=5 * 1024**2,
                                          backupCount=3, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
            logger.addHandler(handler)
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port,
                log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
