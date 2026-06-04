"""
logger.py — Coloured terminal logger using Rich.

Usage:
    from src.utils.logger import get_logger
    log = get_logger("my_module")
    log.info("Starting...")
    log.warning("Something odd")
    log.error("Failed")
"""

import logging
from rich.logging import RichHandler
from rich.console import Console

console = Console()

_loggers: dict = {}


def get_logger(name: str, level: int = logging.INFO) -> logging.Logger:
    """Return a named logger with Rich formatting. Cached."""
    if name in _loggers:
        return _loggers[name]

    logger = logging.getLogger(name)
    logger.setLevel(level)

    if not logger.handlers:
        handler = RichHandler(
            console=console,
            rich_tracebacks=True,
            show_time=True,
            show_path=False,
            markup=True,
        )
        handler.setLevel(level)
        logger.addHandler(handler)
        logger.propagate = False

    _loggers[name] = logger
    return logger
