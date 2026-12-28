"""Coordinate interactive scheduler consent with the existing process lock."""

import logging
import os
import sys
from contextlib import contextmanager

from . import scheduler, settings
from .common import SynoPhotosError
from .config import validate_all_configs
from .exit_codes import ExitCode


def _require_terminal():
    if not sys.stdin.isatty():
        raise scheduler.SchedulerError(
            "Disable the scheduled task before running non-interactively."
        )


def _consent(task):
    _require_terminal()
    logging.info("Scheduled task '%s' is enabled.", task.name)
    try:
        return input(
            "Temporarily disable this task and restore it after successful "
            "initialization? [y/N] "
        ).strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt) as exc:
        raise SynoPhotosError(
            "Scheduler prompt cancelled.", ExitCode.ERROR_ARGUMENTS
        ) from exc


class SchedulerGuard:
    """Track only the task paused by this invocation, across separate prompts."""

    def __init__(self):
        self.name = settings.current.scheduler_task
        self.paused = None
        self.expected = None

    def creation_prompt(self):
        """Bind the combined confirmation to the exact task shown to the user."""
        if self.name:
            self.expected = scheduler.get_task(self.name)
            if self.expected.enabled:
                _require_terminal()
                return (
                    f"Scheduled task '{self.name}' will be re-enabled after successful "
                    "initialization. If deferred, it stays disabled.\n"
                    "Temporarily disable this task and create the configuration "
                    "and missing folders? [y/N] "
                )
            logging.info(
                "Scheduled task '%s' is already disabled and will stay disabled.",
                self.name,
            )
        return "Create this configuration and missing folders? [y/N] "

    def rename_prompt(self, recover):
        """Confirm the task state together with the proposed rename or rollback."""
        action = "roll back the interrupted rename" if recover else "rename this album"
        if self.name:
            self.expected = scheduler.get_task(self.name)
            if self.expected.enabled:
                _require_terminal()
                return (
                    f"Temporarily disable '{self.name}' and {action}? "
                    "The task will resume after verified completion. [y/N] "
                )
            logging.info("Task '%s' will remain disabled.", self.name)
        return f"Proceed to {action}? [y/N] "

    @contextmanager
    def locked(self, acquire):
        """Recheck the confirmed task under lock. Standalone init asks separately."""
        approved = self.expected
        while True:
            with acquire():
                if not self.name:
                    yield True
                    return
                task = scheduler.get_task(self.name)
                if approved is not None and task != approved:
                    raise scheduler.SchedulerError(
                        "Task changed after preview. Check DSM."
                    )
                if not task.enabled or approved is not None:
                    if task.enabled:
                        self.paused = scheduler.change(task, False)
                    self.expected = self.paused or task
                    yield True
                    return
            if not _consent(task):
                logging.info("Cancelled. No scheduler or album changes made.")
                yield False
                return
            approved = task

    def restore(self):
        """Restore only our own verified pause while the application lock is held."""
        if self.paused:
            scheduler.change(self.paused, True)
            self.paused = None

    def finish(self, identifier):
        """Recovery may have finished a rollback without creating the manifest."""
        if not self.paused:
            return
        if os.path.lexists(settings.current.journal_file):
            raise scheduler.SchedulerError(
                "Transaction still pending. Check DSM before resuming."
            )
        if not any(
            cfg["config_path"].stem == identifier for cfg in validate_all_configs()
        ):
            raise scheduler.SchedulerError(
                "Album not ready. Check DSM before resuming."
            )
        self.restore()

    def report(self):
        """Keep the original failure code even when initialization was interrupted."""
        if self.paused:
            logging.info(
                "Automatic reactivation of '%s' not confirmed. Check DSM and keep "
                "sync paused until all albums are initialized.",
                self.name,
            )
