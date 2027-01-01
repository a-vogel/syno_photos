"""Inventory implementation."""

import hashlib
import logging
import os
import stat
from functools import partial
from pathlib import Path

from .common import (
    SynoPhotosError,
    failure_code,
)
from .exit_codes import ExitCode, warn
from .filesystem import (
    open_directory_nofollow,
    safe_component,
)
from .manifests import (
    create_empty_manifest,
    load_validated_manifest,
)
from .planning import (
    build_sync_plan,
    validate_initial_photos_inventory,
)


def is_excluded_file(name):
    """Match regular file basenames, never parent directories."""
    folded = name.casefold()
    return (
        name.startswith("._")
        or folded in {"thumbs.db", "desktop.ini"}
        or folded.endswith((".part", ".tmp"))
    )


def hash_media(handle):
    """Read the entire open file and return its SHA-256 digest."""
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


class _InventoryWalker:  # pylint: disable=too-few-public-methods
    """Collect file metadata through no-follow directory descriptors."""

    def __init__(self, directory, directory_flags, file_flags, metadata_only):
        self.metadata_only = metadata_only
        self.directory = directory
        self.directory_flags = directory_flags
        self.file_flags = file_flags
        self.inventory = {}

    def _entries(self, directory_fd, relative_directory):
        try:
            with os.scandir(directory_fd) as entries:
                return sorted(entries, key=lambda item: item.name)
        except OSError as exc:
            raise SynoPhotosError(
                f"Cannot scan directory "
                f"{relative_directory or self.directory}: {exc}"
            ) from exc

    def _scan_child_directory(self, directory_fd, entry_stat, name, relative_path):
        try:
            child_fd = os.open(name, self.directory_flags, dir_fd=directory_fd)
        except OSError as exc:
            raise SynoPhotosError(
                f"Cannot safely open directory {relative_path}: {exc}"
            ) from exc
        try:
            opened_stat = os.fstat(child_fd)
            if (
                not stat.S_ISDIR(opened_stat.st_mode)
                or opened_stat.st_dev != entry_stat.st_dev
                or opened_stat.st_ino != entry_stat.st_ino
            ):
                raise SynoPhotosError(
                    "Directory changed during inventory: " + str(relative_path)
                )
            self.scan(child_fd, relative_path)
        finally:
            os.close(child_fd)

    def _scan_regular_file(self, directory_fd, entry_stat, name, relative_path):
        try:
            file_fd = os.open(name, self.file_flags, dir_fd=directory_fd)
        except OSError as exc:
            raise SynoPhotosError(
                f"Cannot safely open file {relative_path}: {exc}"
            ) from exc
        try:
            opened_stat = os.fstat(file_fd)
            if (
                not stat.S_ISREG(opened_stat.st_mode)
                or opened_stat.st_dev != entry_stat.st_dev
                or opened_stat.st_ino != entry_stat.st_ino
            ):
                raise SynoPhotosError(
                    "File changed during inventory: " + str(relative_path)
                )
            with os.fdopen(file_fd, "rb") as handle:
                file_fd = None
                digest = None if self.metadata_only else hash_media(handle)
                final_stat = os.fstat(handle.fileno())
            if (
                final_stat.st_size != opened_stat.st_size
                or final_stat.st_mtime_ns != opened_stat.st_mtime_ns
                or final_stat.st_ctime_ns != opened_stat.st_ctime_ns
                or final_stat.st_ino != opened_stat.st_ino
                or final_stat.st_dev != opened_stat.st_dev
            ):
                raise SynoPhotosError(
                    "File changed while being read: " + str(relative_path)
                )
            metadata = {
                "size": final_stat.st_size,
                "mtime_ns": final_stat.st_mtime_ns,
                "ctime_ns": final_stat.st_ctime_ns,
                "device": final_stat.st_dev,
                "inode": final_stat.st_ino,
            }
            if digest is not None:
                metadata["sha256"] = digest
            self.inventory[relative_path.as_posix()] = metadata
        except OSError as exc:
            raise SynoPhotosError(f"Cannot read file {relative_path}: {exc}") from exc
        finally:
            if file_fd is not None:
                os.close(file_fd)

    def _scan_entry(self, directory_fd, relative_directory, entry):
        name = entry.name
        if name == ".syno_photos_quarantine" or name.startswith(
            (
                ".syno_photos_quarantine_",
                ".syno_photos_delete_",
                ".syno_photos_replace_",
            )
        ):
            raise SynoPhotosError(
                f"Reserved quarantine entry: "
                f"{self.directory / relative_directory / name}. "
                "Inspect it manually before continuing.",
                ExitCode.ERROR_QUARANTINE,
            )
        safe_component(name, "inventory entry")
        relative_path = relative_directory / name
        try:
            entry_stat = entry.stat(follow_symlinks=False)
        except OSError as exc:
            raise SynoPhotosError(f"Cannot stat {relative_path}: {exc}") from exc
        if stat.S_ISLNK(entry_stat.st_mode):
            raise SynoPhotosError(
                "Symbolic link found during inventory: " + str(relative_path)
            )
        if not (stat.S_ISDIR(entry_stat.st_mode) or stat.S_ISREG(entry_stat.st_mode)):
            raise SynoPhotosError("Unsupported file type: " + str(relative_path))
        if name == "@eaDir" or (
            name == ".DS_Store" and stat.S_ISREG(entry_stat.st_mode)
        ):
            return
        if stat.S_ISDIR(entry_stat.st_mode):
            self._scan_child_directory(directory_fd, entry_stat, name, relative_path)
            return
        if name.startswith(".syno_photos_copy_") and name.endswith(".tmp"):
            warn(
                ExitCode.WARN_COPY_TEMP,
                "Ignoring incomplete temporary copy file: %s",
                relative_path,
            )
            return
        if is_excluded_file(name):
            return
        self._scan_regular_file(directory_fd, entry_stat, name, relative_path)

    def scan(self, directory_fd, relative_directory):
        """Walk an open directory and add its files to the inventory."""
        for entry in self._entries(directory_fd, relative_directory):
            self._scan_entry(directory_fd, relative_directory, entry)


@failure_code(ExitCode.ERROR_INVENTORY)
def inventory_directory(directory, *, metadata_only=False):
    """Return file metadata using descriptor-relative no-follow access."""
    directory = Path(directory)
    if not directory.is_absolute():
        raise SynoPhotosError("Inventory root must be absolute: " + str(directory))
    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    file_flags = (
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    )
    walker = _InventoryWalker(directory, directory_flags, file_flags, metadata_only)
    root_fd = open_directory_nofollow(directory)
    try:
        root_stat = os.fstat(root_fd)
        if not stat.S_ISDIR(root_stat.st_mode):
            raise SynoPhotosError(
                "Inventory root is not a directory: " + str(directory)
            )
        walker.scan(root_fd, Path())
    finally:
        os.close(root_fd)
    return walker.inventory


def _inventory_sources(manifest, scan=None):
    """Inventory configured sources and enforce unique path ownership."""

    scan = scan or inventory_directory
    inventories = {}
    path_owners = {}
    # A previous release may have tracked files that are now excluded.
    tracked_sources = {
        entry["source_id"]
        for path, entry in manifest["files"].items()
        if not is_excluded_file(path.rsplit("/", 1)[-1])
    }

    for source_id, source_info in manifest["sources"].items():
        source_path = Path(source_info["path"])

        logging.info(
            "Inventorying %s: %s",
            source_id,
            source_path,
        )

        inventory = scan(source_path)

        if (
            not inventory
            and source_info["kind"] != "upload"
            and source_id in tracked_sources
        ):
            raise SynoPhotosError(
                f"Source directory is empty: {source_id} ({source_path})"
            )

        inventories[source_id] = inventory

        for relative_path in inventory:
            if relative_path in path_owners:
                previous_owner = path_owners[relative_path]

                raise SynoPhotosError(
                    f"Relative path collision: {relative_path} belongs to "
                    f"both {previous_owner} and {source_id}."
                )

            path_owners[relative_path] = source_id

        logging.info(
            "%s: %d files inventoried.",
            source_id,
            len(inventory),
        )

    return inventories


def inventory_all_sources(config):
    """Inventory primary, secondary and upload directories."""

    manifest = create_empty_manifest(config)
    return _inventory_sources(manifest)


def inventory_sync_sources(manifest, scan=None):
    """Inventory configured sources using stable manifest IDs."""

    return _inventory_sources(manifest, scan)


@failure_code(ExitCode.ERROR_INVENTORY)
def inventory_sync_state(config, manifest, *, metadata_only=False):
    """
    Inventory all sources and the Photos target
    for an existing album.
    """

    scan = (
        partial(inventory_directory, metadata_only=True)
        if metadata_only
        else inventory_directory
    )
    source_inventories = inventory_sync_sources(manifest, scan)

    logging.info(
        "Inventorying Photos target: %s",
        config["target"],
    )

    photos_inventory = scan(config["target"])

    logging.info(
        "Photos target: %d files inventoried.",
        len(photos_inventory),
    )

    logging.info("Synchronization inventory completed.")

    return source_inventories, photos_inventory


@failure_code(ExitCode.ERROR_INVENTORY)
def inventory_initial_state(config, allowed_transaction_paths=None):
    """
    Inventory all configured sources and the Photos target.
    Validate the initial state without modifying any files.
    """

    source_inventories = inventory_all_sources(config)

    logging.info("Inventorying Photos target: %s", config["target"])

    photos_inventory = inventory_directory(config["target"])

    logging.info("Photos target: %d files inventoried.", len(photos_inventory))

    validate_initial_photos_inventory(
        source_inventories,
        photos_inventory,
        allowed_transaction_paths=allowed_transaction_paths,
    )

    logging.info("Initial inventory and conflict checks successful.")

    return source_inventories, photos_inventory


def prepare_sync_all(configs, scan=inventory_sync_state):
    """
    Prepare synchronization plans for all configured albums.

    No files or manifests are modified.
    All albums must pass validation and inventory before
    the caller is allowed to execute any synchronization.
    """

    prepared = []

    for config in configs:
        logging.info(
            "Preparing synchronization: %s",
            config["name"],
        )

        manifest = load_validated_manifest(config)

        source_inventories, photos_inventory = scan(config, manifest)

        plan = build_sync_plan(
            manifest,
            source_inventories,
            photos_inventory,
        )

        logging.info(
            "Sync plan for %s: "
            "%d to Photos, %d to Uploads, "
            "%d deletions, %d unchanged.",
            config["name"],
            len(plan["copy_to_photos"]),
            len(plan["copy_to_uploads"]),
            len(plan["delete_from_photos"]),
            len(plan["unchanged"]),
        )

        prepared.append(
            {
                "config": config,
                "manifest": manifest,
                "plan": plan,
                "source_inventories": source_inventories,
                "photos_inventory": photos_inventory,
            }
        )

    logging.info(
        "Synchronization preflight successful: %d album(s).",
        len(prepared),
    )

    return prepared
