"""Cli implementation."""

import argparse
import logging
import sys

from . import settings
from .common import (
    SynoPhotosError,
    enable_file_logging,
    is_dry_run,
    require_root,
    setup_console_logging,
)
from .config import (
    validate_all_configs,
)
from .create import create_album
from .exit_codes import ExitCode
from .filesystem import validate_data_volume
from .journal_store import (
    warn_stale_journal_temps,
)
from .locks import (
    ProcessLock,
)
from .rename import rename_album
from .scheduler_guard import SchedulerGuard
from .workflows import (
    initialize_album,
    synchronize_all,
)


class CommandParser(argparse.ArgumentParser):
    """Use the documented argument error status for all subcommands."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(ExitCode.ERROR_ARGUMENTS, f"{self.prog}: error: {message}\n")


def build_parser():
    """Build the command-line parser for album management."""
    parser = CommandParser(description="Synology Photos project management")

    parser.add_argument(
        "--config",
        help="Specify the required settings file outside the installed layout.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Perform validation without persistent changes.",
    )

    sub = parser.add_subparsers(dest="command")

    check_parser = sub.add_parser(
        "check", help="Validate album configurations and directories."
    )
    check_parser.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        default=argparse.SUPPRESS,
        help="Validate without persistent changes.",
    )

    sync_parser = sub.add_parser("sync", help="Synchronize all configured albums.")
    sync_parser.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        default=argparse.SUPPRESS,
        help="Show the synchronization plan without making changes.",
    )

    sync_parser.add_argument(
        "--full-check",
        action="store_true",
        help="Read and hash all media even when adaptive verification is enabled.",
    )

    init_parser = sub.add_parser(
        "init", help="Initialize an album and create its first manifest."
    )

    init_parser.add_argument(
        "--album", required=True, help="Configuration filename without .json."
    )

    init_parser.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        default=argparse.SUPPRESS,
        help="Show the initialization plan without making changes.",
    )

    create = sub.add_parser(
        "create", help="Create an album and optionally initialize it."
    )
    create.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Preview directories and JSON without writing.",
    )

    rename = sub.add_parser("rename", help="Rename a Photos folder in place.")
    rename.add_argument("--album", help="Configuration filename without .json.")
    rename.add_argument(
        "--recover", action="store_true", help="Roll back an interrupted album rename."
    )
    rename.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Preview the rename or rollback without writing.",
    )

    return parser


def initialize_interactively(identifier):
    """Protect standalone initialization and recovery with the scheduler guard."""
    guard = SchedulerGuard()
    try:
        with guard.locked(ProcessLock) as proceed:
            if proceed:
                warn_stale_journal_temps()
                initialize_album(identifier)
                guard.finish(identifier)
    finally:
        guard.report()


def main():
    """Run the selected command and translate failures to an exit status."""
    parser = build_parser()
    args = parser.parse_args()

    if args.command is None:
        args.command = "check"

    dry_run = is_dry_run(args)

    status = setup_console_logging()
    try:
        require_root()
        settings.current = settings.load(args.config)
        settings.validate_directories(settings.current)
        if not dry_run:
            enable_file_logging(settings.current.log_file)

        logging.info("syno_photos.py")
        logging.info("Dry run: %s", dry_run)

        validate_data_volume(
            settings.current.project_root,
            settings.current.photos_root,
            settings.current.run_dir,
        )
        if args.command == "create":
            create_album(dry_run, args.config)
        elif args.command == "rename":
            rename_album(args.album, dry_run, args.recover, args.config)
        elif args.command == "init" and not dry_run:
            initialize_interactively(args.album)
        else:
            with ProcessLock(dry_run=dry_run):
                warn_stale_journal_temps()

                if args.command == "check":
                    validate_all_configs()

                elif args.command == "init":
                    initialize_album(
                        args.album,
                        dry_run=dry_run,
                    )

                elif args.command == "sync":
                    synchronize_all(dry_run=dry_run, full_check=args.full_check)

        code = status.code
        status.log_summary()
    except SynoPhotosError as exc:
        code = exc.code
        logging.error("ABORTED: %s", exc)
    except OSError as exc:
        code = ExitCode.ERROR_FILESYSTEM
        logging.error("ABORTED: %s", exc)
    except Exception:  # pylint: disable=broad-exception-caught
        code = ExitCode.ERROR_INTERNAL
        logging.exception("ABORTED: Unexpected internal error")

    logging.info("Exit code: %d (%s)", code, code.name)
    return code
