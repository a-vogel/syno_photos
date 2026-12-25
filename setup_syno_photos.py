#!/usr/bin/env python3
"""Provision administrative directories and the two permanent quarantine roots."""

import logging
import os
import stat
import sys
from contextlib import ExitStack

from _syno_photos import local_quarantine, settings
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
def install(paths, dry_run):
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
    for folder in missing:
        if dry_run:
            logging.info("DRY RUN: would create %s", folder)
        else:
            _create_private(folder)
    for base in pending:
        path = base / local_quarantine.NAME
        if dry_run:
            logging.info("DRY RUN: would create and protect %s", path)
        else:
            local_quarantine.provision(base, create=True)
            logging.info("Created and verified quarantine: %s", path)
    if not dry_run:
        settings.validate_directories(paths)
        validate_data_volume(paths.run_dir)


def main(argv=None):
    """Run setup with the same settings, dry-run convention and codes as the CLI."""
    parser = CommandParser(description=__doc__)
    parser.add_argument("--config", help="Path to syno_photos.json")
    parser.add_argument(
        "--dry-run", action="store_true", help="Only report planned changes"
    )
    args = parser.parse_args(argv)
    setup_console_logging()
    dry_run = is_dry_run(args)
    try:
        require_root()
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
