"""Journal-driven cleanup of local transaction quarantines."""

import os

from . import local_quarantine as local
from .common import SynoPhotosError, failure_code
from .exit_codes import ExitCode
from .journal_store import write_sync_journal


@failure_code(ExitCode.ERROR_CLEANUP)
def cleanup_delete_quarantines(journal):
    """Persist unlink intent so only interrupted removals may be absent."""
    for operation in journal["operations"]:
        name = operation.get("delete_quarantine_name") or operation.get(
            "replace_quarantine_name"
        )
        if not name or operation.get("cleanup") == "done":
            continue
        with local.directory(journal, operation) as fd:
            try:
                local.verify(fd, name, operation["expected_destination"])
            except FileNotFoundError:
                if (
                    journal["state"] != "rolling_back"
                    and operation.get("cleanup") != "removing"
                ):
                    raise SynoPhotosError(
                        "Missing quarantine before cleanup."
                    ) from None
            else:
                operation["cleanup"] = "removing"
                write_sync_journal(journal)
                os.unlink(name, dir_fd=fd)
            os.fsync(fd)
        operation["cleanup"] = "done"
        write_sync_journal(journal)
    local.cleanup_directories(journal)
