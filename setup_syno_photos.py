#!/usr/bin/env python3
"""Provision administrative directories and the two permanent quarantine roots."""

import json
import logging
import os
import shlex
import stat
import sys
from contextlib import ExitStack
from pathlib import Path

from _syno_photos import local_quarantine, settings, setup_input
from _syno_photos.cli import CommandParser
from _syno_photos.common import (
    SynoPhotosError,
    failure_code,
    is_dry_run,
    require_root,
    setup_console_logging,
)
from _syno_photos.exit_codes import ExitCode
from _syno_photos.filesystem import (
    check_linux_mode,
    open_directory_nofollow,
    validate_data_volume,
)
from _syno_photos.interactive import ask


def _check_private(fd, path):
    info = os.fstat(fd)
    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, 0, 0o700):
        raise SynoPhotosError(f"Expected root:root and mode 0700: {path}")


def _check_log_directory(fd, path):
    info = os.fstat(fd)
    mode = stat.S_IMODE(info.st_mode)
    if info.st_uid != 0 or mode & 0o700 != 0o700 or mode & ~0o755:
        raise SynoPhotosError(f"Unsafe log directory owner or permissions: {path}")
    try:
        check_linux_mode(fd)
    except SynoPhotosError as exc:
        raise SynoPhotosError(f"Cannot verify log directory {path}: {exc}") from exc


def _plan_directory(path, missing, *, log_only):
    """Find the nearest existing parent without traversing symbolic links."""
    current = path
    pending = []
    while True:
        try:
            current.lstat()
            break
        except FileNotFoundError:
            if len(current.parts) <= 2:
                raise SynoPhotosError(f"Missing filesystem root: {current}") from None
            pending.append(current)
            current = current.parent
    fd = open_directory_nofollow(current)
    try:
        if not pending:
            if log_only:
                _check_log_directory(fd, path)
            else:
                _check_private(fd, path)
            logging.info("Verified directory: %s", path)
        else:
            info = os.fstat(fd)
            if info.st_uid != 0 or info.st_mode & 0o022:
                raise SynoPhotosError(f"Unsafe installation parent: {current}")
    finally:
        os.close(fd)
    for folder in reversed(pending):
        missing[folder] = None
    return current


def _create_private(path):
    with ExitStack() as stack:
        parent = open_directory_nofollow(path.parent)
        stack.callback(os.close, parent)
        os.mkdir(path.name, 0o700, dir_fd=parent)
        child = os.open(
            path.name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent
        )
        stack.callback(os.close, child)
        _check_private(child, path)
        os.fsync(child)
        os.fsync(parent)
    logging.info("Created directory: %s", path)


def _plan_admin(paths):
    if paths.log_file.is_symlink() or (
        paths.log_file.exists() and not paths.log_file.is_file()
    ):
        raise SynoPhotosError(
            f"Invalid log path: {paths.log_file}", ExitCode.ERROR_CONFIG
        )
    missing = {}
    private = (paths.album_config_dir, paths.manifest_dir, paths.run_dir)
    for folder in dict.fromkeys(settings.administrative_directories(paths)):
        if local_quarantine.NAME in folder.parts or paths.log_file in (
            folder,
            *folder.parents,
        ):
            raise SynoPhotosError(
                f"Conflicting administrative path: {folder}", ExitCode.ERROR_CONFIG
            )
        log_only = folder == paths.log_file.parent and folder not in private
        existing = _plan_directory(folder, missing, log_only=log_only)
        if folder == paths.run_dir:
            validate_data_volume(existing)
    if paths.journal_file.is_symlink() or paths.journal_file.exists():
        raise SynoPhotosError(
            "Existing transaction journal. Resolve it before setup.",
            ExitCode.ERROR_JOURNAL,
        )
    return missing


@failure_code(ExitCode.ERROR_DIRECTORY)
def _plan(paths, output=None):
    """Check all destinations before creating anything. Never repair existing paths."""
    settings.current = paths
    roots = tuple(dict.fromkeys((paths.project_root, paths.photos_root)))
    validate_data_volume(*roots)
    missing = _plan_admin(paths)
    pending = []
    for base in roots:
        if not local_quarantine.provision(base):
            pending.append(base)
        else:
            logging.info("Verified quarantine: %s", base / local_quarantine.NAME)
    identities = []
    if output is not None:
        setup_input.new_file(str(output))
        _plan_directory(output.parent, missing, log_only=False)
        for folder in (
            *roots,
            *settings.administrative_directories(paths),
            output.parent,
        ):
            while folder in missing:
                folder = folder.parent
            info = folder.lstat()
            identities.append((info.st_dev, info.st_ino))
    return tuple(missing), tuple(pending), identities


@failure_code(ExitCode.ERROR_DIRECTORY)
def install(paths, dry_run, output=None, approved=None):
    """Repeat preflight before applying a confirmed installation."""
    plan = _plan(paths, output)
    if approved is not None and approved != plan:
        raise SynoPhotosError("Setup plan changed. Review it again.")
    missing, pending, _ = plan
    for folder in missing:
        if dry_run:
            logging.info("DRY RUN: would create %s (root:root 0700)", folder)
        else:
            _create_private(folder)
    for base in pending:
        path = base / local_quarantine.NAME
        if dry_run:
            logging.info("DRY RUN: would create and protect %s (root:root 0700)", path)
        else:
            local_quarantine.provision(base, create=True)
            logging.info("Created and verified quarantine: %s", path)
    if not dry_run:
        settings.validate_directories(paths)
        validate_data_volume(paths.run_dir)

    return plan


def _interactive(filename, dry_run):
    logging.info("Interactive setup for a new installation")
    try:
        output, data = setup_input.collect(filename, _plan_directory)
        paths = settings.parse_paths(data)
        logging.info(
            "Settings: %s (root:root 0600)\n%s",
            output,
            json.dumps(data, indent=2, ensure_ascii=False),
        )
        plan = install(paths, True, output)
        if dry_run:
            return
        if ask("Proceed with installation? [y/N] ").lower() not in ("y", "yes"):
            logging.info("Cancelled. No changes made.")
            return
        install(paths, False, output, plan)
        _plan_directory(output.parent, {}, log_only=False)
        setup_input.publish(output, data)
    except ValueError as exc:
        raise SynoPhotosError(str(exc), ExitCode.ERROR_CONFIG) from exc
    command = [
        "/bin/python3",
        "-B",
        str(Path(__file__).resolve().with_name("syno_photos.py")),
    ]
    if output != settings.DEFAULT_CONFIG:
        command.extend(["--config", str(output)])
    logging.info("Settings saved: %s", output)
    logging.info("Next: %s", shlex.join(command + ["create"]))


def main(argv=None):
    """Run setup with the same settings, dry-run convention and codes as the CLI."""
    parser = CommandParser(description=__doc__)
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Create a new settings file without overwriting existing files.",
    )
    parser.add_argument("--config", help="Path to syno_photos.json")
    parser.add_argument(
        "--dry-run", action="store_true", help="Only report planned changes"
    )
    args = parser.parse_args(argv)
    setup_console_logging()
    dry_run = is_dry_run(args)
    try:
        require_root()
        if args.interactive:
            _interactive(args.config, dry_run)
        else:
            install(settings.load(args.config), dry_run)
    except SynoPhotosError as exc:
        logging.error("ABORTED: %s", exc)
        return exc.code
    except OSError as exc:
        logging.error("ABORTED: %s", exc)
        return ExitCode.ERROR_FILESYSTEM
    logging.info("%s completed successfully.", "Dry run" if dry_run else "Setup")
    return ExitCode.SUCCESS


if __name__ == "__main__":
    sys.exit(main())
