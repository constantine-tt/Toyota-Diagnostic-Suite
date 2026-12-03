"""
Centralized Application & Debug Logging for Toyota Diagnostic Suite Pro.
Provides rotating UTF-8 file logging (logs/studio_app.log), uncaught exception
capture (main thread & worker threads), optional stdout logging, and GUI streaming.
"""

import logging
import os
import sys
import tempfile
import threading
import time
from logging.handlers import RotatingFileHandler

LOG_NAME = "toyota_suite"
_LOG_PATH = ""


def get_app_log_path(logs_dir: str = "") -> str:
    """Return the active studio_app.log path."""
    if _LOG_PATH:
        return _LOG_PATH
    if logs_dir:
        return os.path.join(logs_dir, "studio_app.log")
    return ""


def setup_app_logging(logs_dir: str, level: int = logging.DEBUG) -> logging.Logger:
    """Initialize centralized rotating file + optional console logging for the suite."""
    global _LOG_PATH
    logger = logging.getLogger(LOG_NAME)
    logger.setLevel(level)

    if any(isinstance(h, RotatingFileHandler) for h in logger.handlers):
        return logger

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)-5s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # 1. Rotating File Handler (UTF-8 for Greek/Unicode, 2 MB x 3 backups)
    candidate_dirs = [logs_dir, os.path.join(tempfile.gettempdir(), "ToyotaDiagnosticStudio", "logs")]
    for d in candidate_dirs:
        if not d:
            continue
        try:
            os.makedirs(d, exist_ok=True)
            log_path = os.path.join(d, "studio_app.log")
            fh = RotatingFileHandler(log_path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
            fh.setLevel(logging.DEBUG)
            fh.setFormatter(fmt)
            logger.addHandler(fh)
            _LOG_PATH = log_path
            break
        except OSError:
            continue

    # 2. Console Handler (only when stdout exists, e.g. from terminal/.bat)
    if sys.stdout is not None:
        sh = logging.StreamHandler(sys.stdout)
        sh.setLevel(logging.INFO)
        sh.setFormatter(fmt)
        logger.addHandler(sh)

    # 3. Capture uncaught exceptions (main thread & worker threads)
    def _excepthook(exc_type, exc_value, exc_tb):
        logger.critical("Uncaught exception", exc_info=(exc_type, exc_value, exc_tb))
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    def _thread_excepthook(args):
        tname = args.thread.name if args.thread else "unknown"
        logger.critical(
            f"Uncaught thread exception in {tname}",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook

    logger.info("=== Toyota Diagnostic Suite started (log: %s) ===", _LOG_PATH or "(console-only)")
    return logger


def get_logger(module_name: str) -> logging.Logger:
    """Return a child logger (e.g. toyota_suite.probe) inheriting root suite handlers."""
    return logging.getLogger(f"{LOG_NAME}.{module_name}")


class GuiCallbackHandler(logging.Handler):
    """Optional logging handler that forwards formatted records to the Settings log widget."""

    def __init__(self, callback, level=logging.INFO):
        super().__init__(level)
        self.callback = callback
        self.setFormatter(logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s", "%H:%M:%S"))

    def emit(self, record):
        try:
            self.callback(self.format(record))
        except Exception:
            pass


class ThrottledLogFilter:
    """Αποτρέπει το γέμισμα του log από πανομοιότυπα επαναλαμβανόμενα μηνύματα."""

    def __init__(self, min_interval_sec=2.0):
        self.min_interval_sec = float(min_interval_sec)
        self._last_seen = {}
        self._suppressed = {}

    def should_emit(self, key):
        now = time.monotonic()
        prev = self._last_seen.get(key)
        if prev is None or (now - prev) >= self.min_interval_sec:
            count = self._suppressed.pop(key, 0)
            self._last_seen[key] = now
            return True, count
        self._suppressed[key] = self._suppressed.get(key, 0) + 1
        return False, 0
