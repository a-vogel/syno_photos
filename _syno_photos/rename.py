"""Interactive same-parent album renames and explicit crash recovery."""

import logging
import os
from contextlib import contextmanager

from . import config, settings, verification_cache
from . import rename_transaction as transaction
from .common import SynoPhotosError
from .exit_codes import ExitCode
from .interactive import ask, ask_name, exclusive
from .journal_store import load_sync_journal, warn_stale_journal_temps
from .scheduler_guard import SchedulerGuard


def _select(identifier):
    if load_sync_journal():
        raise SynoPhotosError("Finish pending recovery first.", ExitCode.ERROR_JOURNAL)
    paths = config.discover_configs()
    if not paths:
        raise SynoPhotosError("No albums available.", ExitCode.ERROR_ALBUM)
    if identifier is None:
        for index, path in enumerate(paths, 1):
            print(f"{index}. {config.load_config(path)['name']} ({path.stem})")
        while True:
            choice = ask("Album number: ")
            if choice in {str(i) for i in range(1, len(paths) + 1)}:
                identifier = paths[int(choice) - 1].stem
                break
    for path in paths:
        if path.stem == identifier:
            return config.load_config(path)
    raise SynoPhotosError("Unknown album ID.", ExitCode.ERROR_ALBUM)


def _preview(identifier, recover):
    if recover:
        with exclusive(True):
            return transaction.pending(identifier)
    album = _select(identifier)
    print(f"Current Photos folder: {album['target']}")
    name = ask_name("New Photos folder name: ")
    with exclusive(True):
        return transaction.prepare(album, name)


@contextmanager
def _confirmed(plan, recover, config_file):
    """Check for drift under lock before the guard pauses any task."""
    with exclusive(False):
        if settings.load(config_file) != settings.current:
            raise SynoPhotosError(
                "Installation settings changed.", ExitCode.ERROR_CONFIG
            )
        if recover:
            current = transaction.pending(plan.identifier)
        else:
            album = _select(plan.identifier)
            current = transaction.prepare(album, plan.name, plan.timestamp)
        if current != plan:
            raise SynoPhotosError("Album changed. Review again.", ExitCode.ERROR_CONFIG)
        yield


def _apply(plan, recover, guard):
    try:
        verification_cache.invalidate_if_present(plan.identifier)
        if recover:
            transaction.rollback(plan)
        else:
            transaction.execute(plan)
    except (SynoPhotosError, OSError, KeyboardInterrupt):
        if guard.paused and not os.path.lexists(settings.current.journal_file):
            plan.verify(False)
            guard.finish(plan.identifier)
        raise
    guard.finish(plan.identifier)


def rename_album(identifier, dry_run, recover, config_file):
    """Ask outside the lock and bind consent to the same album and task."""
    guard = SchedulerGuard()
    warn_stale_journal_temps()
    plan = _preview(identifier, recover)
    logging.info("Album ID: %s", plan.identifier)
    if recover:
        logging.info("Rollback: restore %s and its original metadata.", plan.old)
    else:
        logging.info("Rename: %s -> %s", plan.old, plan.new)
    logging.info("Source folders and media files will remain unchanged.")
    logging.info(
        "Disable Photo Requests for this folder and its subfolders before %s.",
        "rollback" if recover else "renaming",
    )
    logging.info(
        "An existing Photo Request may stop working or recreate the old folder "
        "and save uploads outside the synchronized album."
    )
    logging.info(
        "Afterward, review sharing links and recreate affected Photo Requests "
        "in Synology Photos. Verify where uploads land."
    )
    if dry_run:
        return
    if ask(guard.rename_prompt(recover)).lower() not in ("y", "yes"):
        logging.info("Cancelled. No scheduler or album changes made.")
        return
    try:
        with guard.locked(lambda: _confirmed(plan, recover, config_file)) as proceed:
            if proceed:
                _apply(plan, recover, guard)
    finally:
        guard.report()
