"""Transaction State implementation."""

import hashlib
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path

from . import local_quarantine as local
from . import settings
from .common import (
    MANIFEST_FILE_MODE,
    MANIFEST_TEMP_PREFIX,
    SynoPhotosError,
    failure_code,
)
from .execution import (
    commit_sync_manifests,
    execute_sync_operations,
)
from .exit_codes import ExitCode
from .filesystem import (
    copy_file_atomic,
    file_matches_metadata,
    move_durable,
    open_directory_nofollow,
    safe_component,
    validate_operation_path,
    verify_file_metadata,
)
from .journal_store import (
    set_journal_state,
    write_sync_journal,
)
from .manifests import (
    get_manifest_path,
    validate_manifest_storage,
)
from .planning import (
    validate_sync_operations,
)
from .quarantine_management import (
    cleanup_delete_quarantines,
)


def _fsync_directory(path):
    directory_fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _stage_operation_backup(transaction_dir, operation, journal_operation, journal):
    expected = operation["expected_destination"]
    if expected is None:
        journal_operation["backup_path"] = None
        return

    destination = Path(operation["destination_root"]) / operation["relative_path"]
    backup = transaction_dir / journal_operation["operation_id"]
    verify_file_metadata(destination, expected)
    copy_file_atomic(destination, backup)
    verify_file_metadata(backup, expected)
    verify_file_metadata(destination, expected)
    journal_operation["backup_path"] = str(backup)
    journal_operation["backup_metadata"] = expected
    journal_operation["state"] = "staged"
    write_sync_journal(journal)


def _copy_manifest_backup(manifest_path, backup_path):
    fd = os.open(str(backup_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with manifest_path.open("rb") as source:
            with os.fdopen(os.dup(fd), "wb") as destination:
                shutil.copyfileobj(source, destination)
                destination.flush()
                os.fsync(destination.fileno())
        os.fsync(fd)
    finally:
        os.close(fd)


def _stage_manifest_backup(transaction_dir, album, album_state, journal):
    manifest_path = get_manifest_path(album["config"])
    backup_path = transaction_dir / (album_state["album_id"] + ".manifest")
    if manifest_path.exists():
        _copy_manifest_backup(manifest_path, backup_path)
        if _manifest_hash(backup_path) != album_state["old_manifest_hash"]:
            raise SynoPhotosError(f"Manifest backup verification failed: {backup_path}")
        album_state["backup_path"] = str(backup_path)
    else:
        if album_state["old_manifest_hash"] is not None:
            raise SynoPhotosError(
                f"Manifest disappeared before backup: {manifest_path}"
            )
        album_state["backup_path"] = None

    # Persist the entry before the journal depends on it for rollback.
    _fsync_directory(transaction_dir)
    album_state["new_manifest"] = album["plan"]["manifest"]
    album_state["manifest_state"] = "pending"
    write_sync_journal(journal)


@failure_code(ExitCode.ERROR_TRANSACTION)
def stage_transaction_backups(prepared, operations, journal):
    """Keep old destinations and manifests until the transaction commits."""
    transaction_dir = settings.current.run_dir / (
        "syno_photos_tx_" + journal["transaction_id"]
    )
    os.mkdir(transaction_dir, 0o700)
    os.chmod(transaction_dir, 0o700)
    _fsync_directory(settings.current.run_dir)

    journal["transaction_dir"] = str(transaction_dir)
    journal["state"] = "prepared"
    write_sync_journal(journal)
    local.prepare(journal)
    write_sync_journal(journal)
    for operation, journal_operation in zip(operations, journal["operations"]):
        _stage_operation_backup(transaction_dir, operation, journal_operation, journal)
    for album, album_state in zip(prepared, journal["albums"]):
        _stage_manifest_backup(transaction_dir, album, album_state, journal)
    _fsync_directory(transaction_dir)


@failure_code(ExitCode.ERROR_CLEANUP)
def cleanup_transaction_backups(journal):
    """Remove transaction backup files after commit or rollback."""
    transaction_dir = journal.get("transaction_dir")
    if not transaction_dir:
        return

    path = Path(transaction_dir)
    if (
        path
        != settings.current.run_dir
        / (
            "syno_photos_tx_"
            + safe_component(journal["transaction_id"], "transaction ID")
        )
        or path.is_symlink()
    ):
        raise SynoPhotosError("Invalid transaction backup directory.")
    if not path.exists():
        return
    info = path.stat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise SynoPhotosError("Unsafe transaction backup directory.")
    allowed = {
        f"op_{index:08d}"
        for index, op in enumerate(journal["operations"])
        if op.get("expected_destination") is not None
    }
    allowed.update(
        album["album_id"] + ".manifest"
        for album in journal["albums"]
        if album.get("old_manifest_hash")
    )
    children = list(path.iterdir())
    for child in children:
        if child.name not in allowed or child.is_symlink() or not child.is_file():
            raise SynoPhotosError(f"Unexpected transaction backup entry: {child}")
    for child in children:
        child.unlink()

    path.rmdir()
    directory_fd = os.open(str(settings.current.run_dir), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _discard_undo(private, operation, name):
    if _matching_entry(private, name, operation.get("installed_identity")):
        device, inode = operation["installed_identity"]
        expected = dict(operation["expected_source"], device=device, inode=inode)
        local.verify(private, name, expected)
        os.unlink(name, dir_fd=private)
        os.fsync(private)


def _matching_entry(fd, name, identity):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or [info.st_dev, info.st_ino] != identity
    ):
        raise SynoPhotosError(f"Unknown temporary file: {name}")
    return True


def cleanup_pending_copy_temp(journal, operation, operation_index):
    """Only remove temps whose inode was recorded before the interruption."""
    name = operation.get("copy_temp_name")
    if not name:
        return
    identity = operation.get("copy_temp_identity")
    destination = _rollback_destination(operation)
    cleanup = f"copy_{operation_index:08d}"
    with local.directory(journal, operation) as private:
        if operation["state"] == "rolling_back":
            _discard_undo(private, operation, f"undo_op_{operation_index:08d}")
        pending = _matching_entry(private, cleanup, identity)
        if destination.parent.exists():
            parent = open_directory_nofollow(destination.parent)
            try:
                if _matching_entry(parent, name, identity):
                    move_durable(parent, name, private, cleanup)
                    pending = _matching_entry(private, cleanup, identity)
            finally:
                os.close(parent)
        if pending:
            os.unlink(cleanup, dir_fd=private)
            os.fsync(private)


def _has_original(private, operation):
    name = operation.get("delete_quarantine_name") or operation.get(
        "replace_quarantine_name"
    )
    if not name:
        return False
    try:
        local.verify(private, name, operation["expected_destination"])
    except FileNotFoundError:
        return False
    return True


def _restore_original(journal, operation, destination):
    name = operation.get("delete_quarantine_name") or operation.get(
        "replace_quarantine_name"
    )
    if not name:
        return
    with local.directory(journal, operation) as private:
        if not _has_original(private, operation):
            return
        parent = open_directory_nofollow(destination.parent)
        try:
            if _destination_exists(destination):
                if not operation.get("replace_quarantine_name"):
                    raise SynoPhotosError("Unexpected destination during restore.")
                _remove_untracked_installed_file(
                    journal, destination, operation, operation["expected_source"]
                )
            move_durable(private, name, parent, destination.name)
        finally:
            os.close(parent)


def _remove_untracked_installed_file(journal, destination, operation, expected_source):
    """Remove a new file only when its journaled inode still matches."""
    current = destination.lstat()
    installed = operation.get("installed_identity")
    if (
        expected_source is None
        or not file_matches_metadata(destination, expected_source)
        or installed != [current.st_dev, current.st_ino]
    ):
        raise SynoPhotosError(
            f"Cannot safely roll back changed destination: {destination}"
        )

    parent_fd = open_directory_nofollow(destination.parent)
    try:
        current = os.stat(
            destination.name,
            dir_fd=parent_fd,
            follow_symlinks=False,
        )
        if (current.st_dev, current.st_ino) != tuple(installed):
            raise SynoPhotosError(f"Rollback target identity changed: {destination}")
        with local.directory(journal, operation, parent_fd) as private:
            name = "undo_" + safe_component(operation["operation_id"], "operation ID")
            move_durable(parent_fd, destination.name, private, name)
            _discard_undo(private, operation, name)
    finally:
        os.close(parent_fd)


def _restore_backed_up_file(destination, operation, exists, old, new):
    """Restore an old destination from its staged transaction backup."""
    if exists and file_matches_metadata(destination, old):
        return

    backup = operation.get("backup_path")
    if not backup:
        raise SynoPhotosError(f"Missing transaction backup for {destination}")
    verify_file_metadata(backup, old)

    current_is_transaction_copy = (
        exists
        and new is not None
        and file_matches_metadata(destination, new)
        and operation.get("installed_identity")
        == [destination.lstat().st_dev, destination.lstat().st_ino]
    )
    if exists and not current_is_transaction_copy:
        raise SynoPhotosError(
            f"Cannot safely roll back changed destination: {destination}"
        )

    installed = operation.get("installed_identity")
    expected_destination = None
    if exists:
        expected_destination = {
            "device": installed[0],
            "inode": installed[1],
        }
    copy_file_atomic(
        backup,
        destination,
        replace=exists,
        expected_source={key: old[key] for key in ("size", "mtime_ns", "sha256")},
        expected_destination=expected_destination,
    )
    verify_file_metadata(destination, old)


def _rollback_operation(journal, operation_index):
    """Roll back one file operation and persist its terminal state."""
    operation = journal["operations"][operation_index]
    destination = _rollback_destination(operation)
    if operation["state"] in ("rolled_back", "planned", "staged"):
        _verify_destination(operation)
        if operation["state"] != "rolled_back":
            operation["state"] = "rolled_back"
            write_sync_journal(journal)
        return
    cleanup_pending_copy_temp(journal, operation, operation_index)
    operation["state"] = "rolling_back"
    write_sync_journal(journal)

    old = operation["expected_destination"]
    new = operation["expected_source"]
    _restore_original(journal, operation, destination)
    try:
        destination.lstat()
        exists = True
    except FileNotFoundError:
        exists = False

    if old is None:
        if exists:
            _remove_untracked_installed_file(journal, destination, operation, new)
    else:
        _restore_backed_up_file(destination, operation, exists, old, new)

    _verify_destination(operation)
    operation["state"] = "rolled_back"
    write_sync_journal(journal)


def _rollback_destination(operation):
    relative = Path(operation["relative_path"])
    for component in relative.parts:
        safe_component(component, "rollback path")
    return validate_operation_path(operation["destination_root"], relative)


def _verify_destination(operation):
    destination = _rollback_destination(operation)
    expected = operation["expected_destination"]
    if expected is not None:
        verify_file_metadata(destination, expected)
    elif _destination_exists(destination):
        raise SynoPhotosError(f"Rollback left an unexpected file: {destination}")


def _manifest_hash(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise SynoPhotosError(f"Unsafe manifest or backup: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _restore_manifest_bytes(path, backup, old_hash, current_hash):
    # The backup and the manifest may reside on different filesystems.
    if not backup or _manifest_hash(Path(backup)) != old_hash:
        raise SynoPhotosError(f"Missing or invalid manifest backup for {path}")
    fd, name = tempfile.mkstemp(
        prefix=MANIFEST_TEMP_PREFIX, suffix=".tmp", dir=str(path.parent)
    )
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as target:
            os.fchmod(target.fileno(), MANIFEST_FILE_MODE)
            with Path(backup).open("rb") as source:
                shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())
        if _manifest_hash(temporary) != old_hash:
            raise SynoPhotosError(f"Staged manifest verification failed: {path}")
        if _manifest_hash(path) != current_hash:
            raise SynoPhotosError(f"Manifest changed during rollback: {path}")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _verify_manifest(album):
    path = Path(album["manifest_path"])
    validate_manifest_storage(path)
    if _manifest_hash(path) != album["old_manifest_hash"]:
        raise SynoPhotosError(f"Manifest rollback verification failed: {path}")


def _rollback_manifest(journal, album):
    """Only replace the transaction's own manifest, never unrelated changes."""
    path = Path(album["manifest_path"])
    validate_manifest_storage(path)
    old_hash = album["old_manifest_hash"]
    current_hash = _manifest_hash(path)
    if album["manifest_state"] == "rolled_back":
        _verify_manifest(album)
        return
    if current_hash != old_hash:
        if current_hash is not None:
            new_hash = album.get("new_manifest_hash")
            if new_hash is not None:
                matches = current_hash == new_hash
            else:
                matches = json.loads(path.read_bytes()) == album["new_manifest"]
            if not matches:
                raise SynoPhotosError(f"Unexpected manifest during rollback: {path}")
        if old_hash is None:
            path.unlink()
        else:
            _restore_manifest_bytes(
                path, album.get("backup_path"), old_hash, current_hash
            )
    _fsync_directory(path.parent)
    _verify_manifest(album)
    album["manifest_state"] = "rolled_back"
    write_sync_journal(journal)


def _verify_originals(journal):
    for operation in journal["operations"]:
        _verify_destination(operation)
    for album in journal["albums"]:
        _verify_manifest(album)


def check_transaction_paths(journal, configs):
    """Bind persisted rollback paths to the current installation before writes."""
    transaction_id = safe_component(journal["transaction_id"], "transaction ID")
    directory = settings.current.run_dir / ("syno_photos_tx_" + transaction_id)
    if directory != Path(journal["transaction_dir"]) or directory.is_symlink():
        raise SynoPhotosError("Unexpected rollback directory.")
    directory_info = directory.lstat()
    if (
        not stat.S_ISDIR(directory_info.st_mode)
        or directory_info.st_uid != os.geteuid()
        or stat.S_IMODE(directory_info.st_mode) != 0o700
    ):
        raise SynoPhotosError("Unsafe rollback directory.")
    by_id = {cfg["config_path"].stem: cfg for cfg in configs}
    for album in journal["albums"]:
        album_id = album["album_id"]
        if Path(album["manifest_path"]) != get_manifest_path(by_id[album_id]):
            raise SynoPhotosError("Manifest path changed since the transaction.")
        if album.get("backup_path") and Path(album["backup_path"]) != directory / (
            album_id + ".manifest"
        ):
            raise SynoPhotosError("Unexpected manifest backup path.")
    for index, operation in enumerate(journal["operations"]):
        config = by_id[operation["album_id"]]
        _check_rollback_operation(operation, index, config, directory, transaction_id)


def _check_rollback_operation(operation, index, config, directory, transaction_id):
    roots = {
        "copy_to_photos": config["target"],
        "delete_from_photos": config["target"],
        "copy_to_uploads": config["sources"][0]["upload"],
    }
    if Path(operation["destination_root"]) != roots[operation["action"]]:
        raise SynoPhotosError("Destination root changed since the transaction.")
    _rollback_destination(operation)
    if (
        operation.get("backup_path")
        and Path(operation["backup_path"]) != directory / f"op_{index:08d}"
    ):
        raise SynoPhotosError("Unexpected operation backup path.")
    if operation.get("operation_id") != f"op_{index:08d}":
        raise SynoPhotosError("Unexpected operation ID.")
    suffix = f"{transaction_id}_{index}"
    delete = operation["action"] == "delete_from_photos"
    replace = not delete and operation["expected_destination"] is not None
    for field, name in (
        ("copy_temp_name", None if delete else f".syno_photos_copy_{suffix}.tmp"),
        ("delete_quarantine_name", f".syno_photos_delete_{suffix}" if delete else None),
        (
            "replace_quarantine_name",
            f".syno_photos_replace_{suffix}" if replace else None,
        ),
    ):
        if operation.get(field) != name:
            raise SynoPhotosError(f"Unexpected rollback name: {field}")


def resume_rollback(journal, configs):
    """Resume undo only, without re-planning against partially restored data."""
    try:
        check_transaction_paths(journal, configs)
        if journal["state"] == "prepared":
            # Staging precedes every destination write. Never execute a plan
            # whose backups might be incomplete after a crash.
            _verify_originals(journal)
            local.cleanup_directories(journal)
            set_journal_state(journal, "rolled_back")
        elif journal["state"] == "rolling_back":
            rollback_sync_journal(journal)
        else:
            raise SynoPhotosError("Expected an interrupted rollback or preparation.")
    except (
        SynoPhotosError,
        OSError,
        KeyError,
        TypeError,
        ValueError,
        IndexError,
    ) as exc:
        raise SynoPhotosError(
            f"Recovery incomplete: {exc}", ExitCode.ERROR_ROLLBACK
        ) from exc


def rollback_sync_journal(journal):
    """Only publish a terminal state after checking all old destinations."""
    try:
        set_journal_state(journal, "rolling_back")
        for index in reversed(range(len(journal["operations"]))):
            _rollback_operation(journal, index)
        for album in journal["albums"]:
            _rollback_manifest(journal, album)

        _verify_originals(journal)
        cleanup_delete_quarantines(journal)
        set_journal_state(journal, "rolled_back")
    except Exception as exc:
        # Keep the direction even if the last journal write failed.
        journal["state"] = "rolling_back"
        raise SynoPhotosError(
            f"Rollback incomplete: {exc}", ExitCode.ERROR_ROLLBACK
        ) from exc


def _original_inputs(journal, album_id, album):
    # Uploads are both a source and a destination. Reconstruct the fingerprint
    # before this transaction. Reconciliation checks every replaced entry.
    inventories = dict(album["source_inventories"])
    if journal.get("workflow") == "initialize":
        return inventories
    uploads = dict(inventories["upload"])
    for op in journal["operations"]:
        if op["album_id"] == album_id and op["action"] == "copy_to_uploads":
            name = op["relative_path"]
            if op["expected_destination"] is None:
                uploads.pop(name, None)
            else:
                uploads[name] = op["expected_destination"]
            verify_file_metadata(
                Path(album["config"]["target"]) / name, op["expected_source"]
            )
    inventories["upload"] = uploads
    return inventories


def _validate_resume_album_inputs(journal, prepared_by_id):
    for album_state in journal["albums"]:
        album = prepared_by_id.get(album_state["album_id"])
        if album is None:
            raise SynoPhotosError("Journal refers to an unconfigured album.")
        fingerprint = hashlib.sha256(
            json.dumps(
                _original_inputs(journal, album_state["album_id"], album),
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        if fingerprint != album_state["inventory_hash"]:
            raise SynoPhotosError(
                "Inputs changed during interrupted synchronization; "
                "transaction rolled back."
            )

        manifest_path = Path(album_state["manifest_path"])
        try:
            manifest_bytes = manifest_path.read_bytes()
        except FileNotFoundError:
            manifest_hash = None
            current_manifest = None
        except OSError as exc:
            raise SynoPhotosError(
                f"Cannot inspect manifest during recovery: {exc}"
            ) from exc
        else:
            manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
            try:
                current_manifest = json.loads(manifest_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                current_manifest = None

        matches_old = manifest_hash == album_state["old_manifest_hash"]
        matches_new_contents = current_manifest == album_state.get("new_manifest")
        matches_committed_hash = (
            album_state["manifest_state"] == "committed"
            and album_state.get("new_manifest_hash") is not None
            and manifest_hash == album_state["new_manifest_hash"]
        )
        if not (matches_old or matches_new_contents or matches_committed_hash):
            raise SynoPhotosError(
                "Manifest changed during interrupted synchronization; "
                "transaction rollback was attempted."
            )

        album["plan"] = {"manifest": album_state["new_manifest"]}


def _destination_exists(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _build_resume_operation(saved, index, old):
    return {
        "action": saved["action"],
        "album": saved["album_id"],
        "source_id": saved["source_id"],
        "relative_path": saved["relative_path"],
        "source_root": (Path(saved["source_root"]) if saved["source_root"] else None),
        "destination_root": Path(saved["destination_root"]),
        "expected_source": saved["expected_source"],
        "expected_destination": old,
        "replace": saved["replace"],
        "_journal_index": index,
    }


def _resume_one_operation(journal, saved, index):
    destination = Path(saved["destination_root"]) / saved["relative_path"]
    cleanup_pending_copy_temp(journal, saved, index)
    old = saved["expected_destination"]
    new = saved["expected_source"]
    exists = _destination_exists(destination)
    with local.directory(journal, saved) as private:
        quarantine_exists = _has_original(private, saved)

    completed = (saved["action"] == "delete_from_photos" and not exists) or (
        saved["action"] != "delete_from_photos"
        and exists
        and new is not None
        and file_matches_metadata(destination, new)
    )
    if completed:
        if old is not None and not quarantine_exists:
            raise SynoPhotosError("Missing original during recovery.")
        if exists:
            info = destination.lstat()
            if saved.get("installed_identity") != [info.st_dev, info.st_ino]:
                raise SynoPhotosError("Unexpected installed identity.")
        saved["state"] = "committed"
        write_sync_journal(journal)
        return None

    matches_old = (not exists and old is None) or (
        exists and old is not None and file_matches_metadata(destination, old)
    )
    restored = not exists and saved.get("replace_quarantine_name") and quarantine_exists
    if restored:
        _restore_original(journal, saved, destination)
        exists = True
        matches_old = old is not None and file_matches_metadata(destination, old)
    if not matches_old or (quarantine_exists and not restored):
        raise SynoPhotosError(
            "Destination state is ambiguous; transaction rolled back."
        )
    return _build_resume_operation(saved, index, old)


def _reconcile_resume_operations(journal):
    pending = []
    for index, saved in enumerate(journal["operations"]):
        operation = _resume_one_operation(journal, saved, index)
        if operation is not None:
            pending.append(operation)
    return pending


def _commit_resumed_operations(journal, prepared, pending):
    validated = validate_sync_operations(pending)
    journal["state"] = "running"
    write_sync_journal(journal)
    count = execute_sync_operations(validated, journal=journal)
    journal["state"] = "committing"
    write_sync_journal(journal)
    commit_sync_manifests(prepared, journal=journal)
    return count


@failure_code(ExitCode.ERROR_CLEANUP)
def finish_transaction(journal):
    """Complete only the irreversible phase after durable manifest commits."""
    for album in journal["albums"]:
        if (
            not album.get("new_manifest_hash")
            or album["manifest_state"] != "committed"
            or _manifest_hash(Path(album["manifest_path"]))
            != album.get("new_manifest_hash")
        ):
            raise SynoPhotosError("Cannot verify committed manifest.")
    if journal["state"] == "committing":
        set_journal_state(journal, "cleaning_up")
    if journal["state"] != "cleaning_up":
        raise SynoPhotosError("Invalid cleanup state.")
    cleanup_delete_quarantines(journal)
    set_journal_state(journal, "complete")
    cleanup_transaction_backups(journal)
    settings.current.journal_file.unlink()
    fd = os.open(str(settings.current.run_dir), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@failure_code(ExitCode.ERROR_RECOVERY)
def resume_sync_journal(journal, prepared):
    """Resume only when the complete inventoried input state is unchanged."""
    if journal["state"] not in ("running", "committing"):
        raise SynoPhotosError(
            "Cannot resume forward execution in this transaction state."
        )
    check_transaction_paths(journal, [item["config"] for item in prepared])
    prepared_by_id = {album["config"]["config_path"].stem: album for album in prepared}
    try:
        _validate_resume_album_inputs(journal, prepared_by_id)
        pending = _reconcile_resume_operations(journal)
        count = _commit_resumed_operations(
            journal, list(prepared_by_id.values()), pending
        )
    except Exception as exc:
        if journal["state"] not in ("complete", "rolled_back"):
            try:
                rollback_sync_journal(journal)
            except Exception as rollback_exc:
                raise SynoPhotosError(
                    f"Resume failed: {exc}; rollback is incomplete: " f"{rollback_exc}",
                    ExitCode.ERROR_ROLLBACK,
                ) from exc
        raise

    # This irreversible cleanup phase stays outside the rollback boundary.
    finish_transaction(journal)
    return count
