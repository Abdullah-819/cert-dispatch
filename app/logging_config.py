"""Console + rotating file logging. Never log credentials."""

import logging
import logging.handlers
from pathlib import Path

from app.config import Settings

_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def setup_logging(settings: Settings) -> None:
    root = logging.getLogger()
    if getattr(root, "_cert_dispatch_configured", False):
        return
    root.setLevel(settings.log_level.upper())
    formatter = logging.Formatter(_FORMAT)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root.addHandler(console)

    Path(settings.log_dir).mkdir(parents=True, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
        Path(settings.log_dir) / "app.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)
    root._cert_dispatch_configured = True  # type: ignore[attr-defined]
