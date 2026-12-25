"""Execution implementation."""

import hashlib
import json
import logging
import os
import stat
from contextlib import nullcontext
from datetime import datetime
from functools import partial

from . import local_quarantine as local
from .common import (
    SynoPhotosError,
    failure_code,
)
from .exit_codes import ExitCode
from .filesystem import (
    copy_file_atomic,
    ensure_parent_directories,
    move_durable,
    open_directory_nofollow,
    validate_operation_path,
    verify_file_metadata,
    verify_open_file_metadata,
)
from .journal_store import (
    write_sync_journal,
)
from .manifests import (
    get_manifest_path,
    save_manifest,
)


@failure_code(ExitCode.ERROR_INTEGRITY)
def _validate_operation_for_execution(operation):
    source = None
    destination = validate_operation_path(
        operation["destination_root"],
        operation["relative_path"],
        allow_missing_leaf=True,
    )
    if operation["action"] != "delete_from_photos":
        source = validate_operation_path(
            operation["source_root"],
            operation["relative_path"],
            allow_missing_leaf=False,
        )
        verify_file_metadata(source, operation["expected_source"])

    expected = operation["expected_destination"]
    if expected is None:
        try:
            destination.lstat()
        except FileNotFoundError:
            pass
        else:
            raise SynoPhotosError(
                f"Destination appeared before execution: {destination}"
            )
    else:
        verify_file_metadata(destination, expected)
    return source, destination


def _record_prepared_install(journal, journal_operation, temp_name, identity):
    if journal_operation is None or temp_name != journal_operation.get(
        "copy_temp_name"
    ):
        raise SynoPhotosError("Copy temp does not match its journal operation.")
    journal_operation["copy_temp_identity"] = identity
    journal_operation["installed_identity"] = identity
    journal_operation["state"] = "install_prepared"
    write_sync_journal(journal)


@failure_code(ExitCode.ERROR_INTEGRITY)
def _revalidate_copy_destination(operation, destination):
    ensure_parent_directories(operation["destination_root"], operation["relative_path"])
    source = validate_operation_path(
        operation["source_root"],
        operation["relative_path"],
        allow_missing_leaf=False,
    )
    destination = validate_operation_path(
        operation["destination_root"],
        operation["relative_path"],
        allow_missing_leaf=True,
    )
    verify_file_metadata(source, operation["expected_source"])

    expected = operation["expected_destination"]
    if expected is None:
        try:
            destination.lstat()
        except FileNotFoundError:
            pass
        else:
            raise SynoPhotosError(
                f"Destination appeared during execution: {destination}"
            )
    else:
        verify_file_metadata(destination, expected)
    return source, destination


def _log_upload_copy(operation, source, destination):
    expected = operation["expected_destination"]
    old_hash = expected["sha256"] if expected is not None else "<none>"
    logging.info(
        "UPLOAD COPY: album=%s path=%s source=%s destination=%s "
        "old_sha256=%s new_sha256=%s",
        operation["album"],
        operation["relative_path"],
        source,
        destination,
        old_hash,
        operation["expected_source"]["sha256"],
    )


@failure_code(ExitCode.ERROR_COPY)
def _execute_copy_operation(operation, destination, journal_operation, journal):
    source, destination = _revalidate_copy_destination(operation, destination)
    if operation["action"] == "copy_to_uploads":
        _log_upload_copy(operation, source, destination)

    callback = None
    if journal_operation is not None:
        callback = partial(_record_prepared_install, journal, journal_operation)
    context = (
        local.directory(journal, journal_operation)
        if journal_operation
        else nullcontext()
    )
    with context as private_fd:
        copy_identity = copy_file_atomic(
            source,
            destination,
            private_fd=private_fd,
            replace=operation["expected_destination"] is not None,
            expected_source=operation["expected_source"],
            expected_destination=operation["expected_destination"],
            temporary_name=(
                journal_operation.get("copy_temp_name")
                if journal_operation is not None
                else None
            ),
            on_temp_created=callback,
            replace_quarantine_name=(
                journal_operation.get("replace_quarantine_name")
                if journal_operation is not None
                else None
            ),
        )
    if journal_operation is not None:
        journal_operation["state"] = "new_installed"
        journal_operation["installed_identity"] = list(copy_identity)
        write_sync_journal(journal)
    verify_file_metadata(destination, operation["expected_source"])
    if journal_operation is not None:
        journal_operation["state"] = "verified"
        write_sync_journal(journal)


@failure_code(ExitCode.ERROR_DELETE)
def _execute_delete_operation(
    destination, expected_destination, journal_operation, journal
):
    parent_fd = open_directory_nofollow(destination.parent)
    quarantine_name = journal_operation.get("delete_quarantine_name")
    if not quarantine_name:
        os.close(parent_fd)
        raise SynoPhotosError("Deletion operation has no journal quarantine name.")
    try:
        target_fd = os.open(
            destination.name,
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=parent_fd,
        )
        try:
            before = os.fstat(target_fd)
            if not stat.S_ISREG(before.st_mode):
                raise SynoPhotosError(
                    f"Deletion target is not a regular file: {destination}"
                )
            verify_open_file_metadata(target_fd, expected_destination, destination)
        finally:
            os.close(target_fd)

        with local.directory(journal, journal_operation, parent_fd) as private:
            move_durable(parent_fd, destination.name, private, quarantine_name)
            moved = os.stat(quarantine_name, dir_fd=private, follow_symlinks=False)
            if (moved.st_dev, moved.st_ino) != (before.st_dev, before.st_ino):
                move_durable(private, quarantine_name, parent_fd, destination.name)
                raise SynoPhotosError(
                    f"Deletion target changed during rename: {destination}"
                )
        if journal_operation is not None:
            journal_operation["quarantined_identity"] = [
                moved.st_dev,
                moved.st_ino,
            ]
            journal_operation["state"] = "old_quarantined"
            write_sync_journal(journal)
    finally:
        os.close(parent_fd)

    if journal_operation is not None:
        journal_operation["state"] = "verified"
        write_sync_journal(journal)
    logging.info("Deleted Photos file: %s", destination)


def _execute_one_operation(item, operation_index, dry_run, journal):
    operation = item["operation"]
    action = operation["action"]
    source, destination = _validate_operation_for_execution(operation)
    if dry_run:
        if action == "delete_from_photos":
            logging.info("DRY RUN: would delete %s", destination)
        else:
            logging.info("DRY RUN: would copy %s -> %s", source, destination)
        return

    journal_operation = None
    if journal is not None:
        index = operation.get("_journal_index", operation_index)
        journal_operation = journal["operations"][index]
        journal_operation["state"] = "intent_durable"
        write_sync_journal(journal)

    if action in ("copy_to_photos", "copy_to_uploads"):
        _execute_copy_operation(operation, destination, journal_operation, journal)
    elif action == "delete_from_photos":
        _execute_delete_operation(
            destination,
            operation["expected_destination"],
            journal_operation,
            journal,
        )
    else:
        raise SynoPhotosError(f"Unknown synchronization action: {action}")

    if journal_operation is not None:
        journal_operation["state"] = "committed"
        write_sync_journal(journal)


@failure_code(ExitCode.ERROR_TRANSACTION)
def execute_sync_operations(validated_operations, dry_run=False, journal=None):
    """Execute prevalidated operations with per-operation revalidation."""
    completed = 0
    for operation_index, item in enumerate(validated_operations):
        _execute_one_operation(item, operation_index, dry_run, journal)
        completed += 1
    logging.info("Synchronization file operations completed: %d.", completed)
    return completed


def _find_album_journal_state(journal, album_id):
    if journal is None:
        return None
    return next(
        (item for item in journal["albums"] if item["album_id"] == album_id),
        None,
    )


def _manifest_already_committed(config, journal, prior):
    if prior is None:
        return False
    manifest_path = get_manifest_path(config)
    current_bytes = manifest_path.read_bytes() if manifest_path.exists() else None
    current_hash = (
        hashlib.sha256(current_bytes).hexdigest() if current_bytes is not None else None
    )
    if prior["manifest_state"] == "committed":
        if current_hash != prior.get("new_manifest_hash"):
            raise SynoPhotosError(
                "Committed manifest changed during transaction: " f"{manifest_path}"
            )
        return True

    if current_bytes is not None:
        try:
            current_manifest = json.loads(current_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            current_manifest = None
        if current_manifest == prior.get("new_manifest"):
            prior["manifest_state"] = "committed"
            prior["new_manifest_hash"] = current_hash
            write_sync_journal(journal)
            return True

    if current_hash != prior["old_manifest_hash"]:
        raise SynoPhotosError(f"Manifest changed during transaction: {manifest_path}")
    return False


def _record_manifest_pending(journal, album_id, manifest):
    if journal is None:
        return
    for album_state in journal["albums"]:
        if album_state["album_id"] == album_id:
            album_state["new_manifest"] = manifest
            break
    write_sync_journal(journal)


def _record_manifest_committed(journal, config):
    if journal is None:
        return
    album_id = config["config_path"].stem
    for album_state in journal["albums"]:
        if album_state["album_id"] == album_id:
            album_state["manifest_state"] = "committed"
            album_state["new_manifest_hash"] = hashlib.sha256(
                get_manifest_path(config).read_bytes()
            ).hexdigest()
            break
    write_sync_journal(journal)


def _commit_one_manifest(album, journal):
    config = album["config"]
    album_id = config["config_path"].stem
    prior = _find_album_journal_state(journal, album_id)
    if _manifest_already_committed(config, journal, prior):
        return config["name"]

    manifest = album["plan"]["manifest"]
    manifest["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    _record_manifest_pending(journal, album_id, manifest)
    logging.info("Committing manifest for album %s.", config["name"])
    save_manifest(config, manifest)
    _record_manifest_committed(journal, config)
    logging.info("Manifest committed successfully: %s", config["name"])
    return config["name"]


@failure_code(ExitCode.ERROR_MANIFEST)
def commit_sync_manifests(prepared, journal=None):
    """Commit each manifest after all file operations have succeeded."""
    committed = [_commit_one_manifest(album, journal) for album in prepared]
    logging.info("Manifest commit completed: %d album(s).", len(committed))
    return committed
