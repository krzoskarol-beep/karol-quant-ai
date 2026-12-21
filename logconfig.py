"""Logowanie błędów z rotacją (Etap 10 audytu).

Jeden punkt konfiguracji logowania: konsola + plik logs/quant.log
(rotacja 5 MB x 5 plików). Poziom przez env QUANT_LOG_LEVEL.
"""
import logging
import os
from logging.handlers import RotatingFileHandler

import config

_configured = False


def setup(level=None):
    global _configured
    if _configured:
        return logging.getLogger("quant")
    level = level or os.environ.get("QUANT_LOG_LEVEL", "INFO")
    os.makedirs(config.LOGS_DIR, exist_ok=True)
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z")
    root = logging.getLogger("quant")
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    fh = RotatingFileHandler(os.path.join(config.LOGS_DIR, "quant.log"),
                             maxBytes=5_000_000, backupCount=5,
                             encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    root.addHandler(ch)
    # moduły projektu logują jako 'quant.*' — przepuść przez root 'quant'
    for name in ("quant.broker",):
        logging.getLogger(name).propagate = True
    _configured = True
    return root
