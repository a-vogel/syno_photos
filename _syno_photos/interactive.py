"""Shared interactive prompts and process lock retry."""

from contextlib import ExitStack, contextmanager

from .common import SynoPhotosError
from .exit_codes import ExitCode
from .locks import LockBusy, ProcessLock


def ask(label, default=""):
    """Read an answer or cancel cleanly."""
    try:
        return input(label).strip() or default
    except (KeyboardInterrupt, EOFError) as exc:
        raise SynoPhotosError("Operation cancelled.", ExitCode.ERROR_ARGUMENTS) from exc


@contextmanager
def exclusive(preview):
    """Let the user retry a busy lock without repeating the preview."""
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(ProcessLock(dry_run=preview))
                break
            except LockBusy:
                ask(
                    "Another operation holds the syno_photos lock. "
                    "Press Enter to retry or Ctrl+C to cancel. "
                )
        yield
