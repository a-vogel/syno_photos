"""Process status for the CLI and DSM Task Scheduler."""

import logging
from enum import IntEnum


class ExitCode(IntEnum):
    """Stable public codes. Higher warning numbers take precedence."""

    SUCCESS = 0
    WARN_GENERAL = 10
    WARN_NO_CONFIG = 11
    WARN_COPY_TEMP = 12
    WARN_JOURNAL_TEMP = 13
    WARN_JOURNAL_INSPECTION = 14
    WARN_RECOVERY = 15
    WARN_DELETE = 16
    WARN_CONFLICT_RESOLVED = 17
    WARN_CACHE = 18

    ERROR_ARGUMENTS = 20
    ERROR_PRIVILEGES = 21
    ERROR_CONFIG = 22
    ERROR_ALBUM = 23
    ERROR_LOCK = 24
    ERROR_SCHEDULER = 25
    ERROR_FILESYSTEM = 30
    ERROR_DIRECTORY = 31
    ERROR_MANIFEST = 32
    ERROR_INVENTORY = 33
    ERROR_CONFLICT = 34
    ERROR_INTEGRITY = 35
    ERROR_COPY = 36
    ERROR_DELETE = 37
    ERROR_JOURNAL = 40
    ERROR_TRANSACTION = 41
    ERROR_QUARANTINE = 42
    ERROR_RECOVERY = 43
    ERROR_ROLLBACK = 44
    ERROR_CLEANUP = 45
    ERROR_CACHE = 46
    ERROR_GENERAL = 90
    ERROR_INTERNAL = 99


def warn(code, message, *args):
    """Keep the warning category independent of its wording."""
    logging.warning(message, *args, extra={"exit_code": code}, stacklevel=2)


class RunStatus(logging.Filter):
    """Observe stderr once per record, including nonfatal cleanup errors."""

    def __init__(self):
        super().__init__()
        self.code = ExitCode.SUCCESS
        self.warnings = 0

    def filter(self, record):
        if record.levelno >= logging.ERROR:
            self.code = getattr(record, "exit_code", ExitCode.ERROR_GENERAL)
        elif record.levelno >= logging.WARNING:
            self.warnings += 1
            self.code = max(
                self.code, getattr(record, "exit_code", ExitCode.WARN_GENERAL)
            )
        return True

    def log_summary(self):
        """Report the outcome after all resources have been released."""
        if self.code == ExitCode.SUCCESS:
            logging.info("Operation completed successfully.")
        elif self.code >= ExitCode.ERROR_ARGUMENTS:
            logging.info("Operation finished with errors.")
        else:
            logging.info("Operation finished with %d warning(s).", self.warnings)
