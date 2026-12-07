"""Console + rotating file logging."""

import logging
from logging.handlers import RotatingFileHandler

from .config import Settings

_FMT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def setup_logging(settings: Settings) -> None:
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("zayona")
    root.setLevel(settings.log_level)
    root.handlers.clear()
    for handler in (
        logging.StreamHandler(),
        RotatingFileHandler(
            settings.log_dir / "zayona.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        ),
    ):
        handler.setFormatter(logging.Formatter(_FMT))
        root.addHandler(handler)
