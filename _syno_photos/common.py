"""Shared constants and base error type."""

import logging
import os
import sys
from functools import wraps
from logging.handlers import WatchedFileHandler

from .exit_codes import ExitCode, RunStatus

VERSION = 1

LOG_FORMAT = "%(asctime)s %(levelname)-5s %(message)s"

SYNC_JOURNAL_VERSION = 2

MANIFEST_SUFFIX = ".json"

MANIFEST_BACKUP_SUFFIX = ".bak"

MANIFEST_TEMP_PREFIX = ".syno_photos_"

MANIFEST_FILE_MODE = 0o600

MANIFEST_DIR_MODE = 0o700


class SynoPhotosError(Exception):
    """Application-specific error."""

    def __init__(self, message, code=ExitCode.ERROR_GENERAL):
        super().__init__(message)
        self.code = code


def failure_code(code):
    """Classify failures at operation boundaries, preserving specific inner codes."""

    def decorate(function):
        @wraps(function)
        def run(*args, **kwargs):
            try:
                return function(*args, **kwargs)
            except SynoPhotosError as exc:
                if exc.code == ExitCode.ERROR_GENERAL:
                    exc.code = code
                raise
            except OSError as exc:
                raise SynoPhotosError(str(exc), code) from exc

        return run

    return decorate


def is_dry_run(args):
    """Return whether the command-line or environment enables dry-run."""
    return args.dry_run or os.environ.get("DRY_RUN", "0").lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def require_root():
    """Reject execution when the effective user is not root."""
    if os.geteuid() != 0:
        raise SynoPhotosError(
            "This script must be run as root.", ExitCode.ERROR_PRIVILEGES
        )


def setup_console_logging():
    """Report startup errors even before the settings file is loaded."""
    status = RunStatus()
    stdout = logging.StreamHandler(sys.stdout)
    stdout.addFilter(lambda record: record.levelno == logging.INFO)
    stderr = logging.StreamHandler(sys.stderr)
    stderr.setLevel(logging.WARNING)
    stderr.addFilter(status)
    handlers = [stdout, stderr]
    logging.addLevelName(logging.WARNING, "WARN")
    logging.addLevelName(logging.CRITICAL, "CRIT")
    logging.basicConfig(
        level=logging.INFO, handlers=handlers, force=True, format=LOG_FORMAT
    )
    return status


def enable_file_logging(log_file):
    """Add the configured log for regular runs only."""
    handler = WatchedFileHandler(log_file, encoding="utf-8")
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logging.getLogger().addHandler(handler)
