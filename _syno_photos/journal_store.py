"""Journal Store implementation."""

import hashlib
import json
import logging
import os
import stat
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import settings
from .common import (
    SYNC_JOURNAL_VERSION,
    SynoPhotosError,
    failure_code,
)
from .exit_codes import ExitCode, warn
from .manifests import (
    get_manifest_path,
)


def validate_journal_directory():
    """Require the journal location to be a private root-owned directory."""
    try:
        info = settings.current.run_dir.lstat()
    except OSError as exc:
        raise SynoPhotosError(
            f"Cannot inspect journal directory {settings.current.run_dir}: {exc}"
        ) from exc

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise SynoPhotosError(
            "Journal directory must be a root-owned directory with mode 0700: "
            + str(settings.current.run_dir)
        )


def _validate_journal_envelope(data):
    if not isinstance(data, dict):
        raise SynoPhotosError("Transaction journal root must be an object.")
    if data.get("format_version") != SYNC_JOURNAL_VERSION:
        raise SynoPhotosError("Unsupported transaction journal version.")
    if not isinstance(data.get("transaction_id"), str) or not data["transaction_id"]:
        raise SynoPhotosError("Invalid transaction journal ID.")
    if data.get("state") not in (
        "prepared",
        "running",
        "committing",
        "cleaning_up",
        "rolling_back",
        "complete",
        "rolled_back",
    ):
        raise SynoPhotosError("Invalid transaction journal state.")
    if not isinstance(data.get("albums"), list):
        raise SynoPhotosError("Invalid transaction journal albums.")
    if not isinstance(data.get("operations"), list):
        raise SynoPhotosError("Invalid transaction journal operations.")
    return data


def _validate_journal_album_states(albums):
    for album in albums:
        if not isinstance(album, dict):
            raise SynoPhotosError("Invalid transaction journal album entry.")
        if album.get("manifest_state") not in (
            "pending",
            "committed",
            "rolled_back",
        ):
            raise SynoPhotosError("Invalid transaction manifest state.")


def _validate_journal_operation_states(operations):
    allowed_operation_states = {
        "planned",
        "intent_durable",
        "staged",
        "old_quarantined",
        "install_prepared",
        "new_installed",
        "verified",
        "committed",
        "rolling_back",
        "rolled_back",
    }
    for operation in operations:
        if not isinstance(operation, dict):
            raise SynoPhotosError("Invalid transaction journal operation.")
        if operation.get("cleanup") not in (None, "removing", "done"):
            raise SynoPhotosError("Invalid quarantine cleanup state.")
        if operation.get("state") not in allowed_operation_states:
            raise SynoPhotosError("Invalid transaction operation state.")


@failure_code(ExitCode.ERROR_JOURNAL)
def validate_journal_data(data):
    """Validate the versioned transaction journal envelope and states."""
    data = _validate_journal_envelope(data)
    _validate_journal_album_states(data["albums"])
    _validate_journal_operation_states(data["operations"])
    return True


def _journal_path_state(path, expected_type, expected_mode):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unreadable"

    if (
        not expected_type(info.st_mode)
        or info.st_uid != 0
        or stat.S_IMODE(info.st_mode) != expected_mode
        or info.st_nlink != 1
    ):
        return "unsafe"
    return "present"


def _temporary_journal_summary(data):
    if not isinstance(data, dict):
        return "metadata=invalid", "unknown"

    fields = {
        "workflow": data.get("workflow", "sync"),
        "state": data.get("state", "unknown"),
        "transaction_id": data.get("transaction_id", "unknown"),
    }
    album_id = data.get("initialization_album_id")
    if not isinstance(album_id, str):
        albums = data.get("albums")
        if (
            isinstance(albums, list)
            and len(albums) == 1
            and isinstance(albums[0], dict)
        ):
            album_id = albums[0].get("album_id")
    if isinstance(album_id, str):
        fields["album"] = album_id

    safe_fields = {
        key: value[:100] if isinstance(value, str) else "invalid"
        for key, value in fields.items()
    }
    summary = "metadata=" + json.dumps(
        safe_fields, ensure_ascii=True, separators=(",", ":")
    )
    return summary, _temporary_transaction_directory_state(data)


def _read_temporary_journal_summary(run_fd, name, initial_info):
    if (
        not stat.S_ISREG(initial_info.st_mode)
        or initial_info.st_uid != 0
        or stat.S_IMODE(initial_info.st_mode) != 0o600
        or initial_info.st_nlink != 1
    ):
        return "metadata=not-read-unsafe-file", "unknown"

    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(name, flags, dir_fd=run_fd)
    except OSError:
        return "metadata=unreadable", "unknown"

    try:
        opened_info = os.fstat(fd)
        if (opened_info.st_dev, opened_info.st_ino) != (
            initial_info.st_dev,
            initial_info.st_ino,
        ):
            return "metadata=file-changed-during-inspection", "unknown"
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            try:
                data = json.load(handle)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                return "metadata=invalid-or-incomplete-json", "unknown"
        return _temporary_journal_summary(data)
    finally:
        if fd >= 0:
            os.close(fd)


def _temporary_transaction_directory_state(data):
    if not isinstance(data, dict):
        return "unknown"
    transaction_dir = data.get("transaction_dir")
    if not isinstance(transaction_dir, str):
        return "unknown"

    path = Path(transaction_dir)
    if path.parent != settings.current.run_dir or not path.name.startswith(
        "syno_photos_tx_"
    ):
        return "invalid"
    return _journal_path_state(path, stat.S_ISDIR, 0o700)


@failure_code(ExitCode.ERROR_JOURNAL)
def warn_stale_journal_temps():
    """Log leftover journal temps without using or deleting them."""
    run_flags = (
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        run_fd = os.open(str(settings.current.run_dir), run_flags)
    except OSError as exc:
        raise SynoPhotosError(
            f"Cannot inspect journal temp files in {settings.current.run_dir}: {exc}"
        ) from exc

    try:
        run_info = os.fstat(run_fd)
        if (
            not stat.S_ISDIR(run_info.st_mode)
            or run_info.st_uid != 0
            or stat.S_IMODE(run_info.st_mode) != 0o700
        ):
            raise SynoPhotosError(
                "Journal temp directory must be root-owned with mode 0700: "
                + str(settings.current.run_dir)
            )

        names = sorted(
            name
            for name in os.listdir(run_fd)
            if name.startswith(".syno_photos_journal_") and name.endswith(".tmp")
        )
        if not names:
            return

        canonical_state = _journal_path_state(
            settings.current.journal_file, stat.S_ISREG, 0o600
        )
        for name in names:
            try:
                info = os.stat(name, dir_fd=run_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                warn(
                    ExitCode.WARN_JOURNAL_INSPECTION,
                    "leftover journal temp could not be inspected: file=%s",
                    name,
                )
                continue

            age_seconds = max(0, int(time.time() - info.st_mtime))
            metadata, transaction_state = _read_temporary_journal_summary(
                run_fd, name, info
            )

            warn(
                ExitCode.WARN_JOURNAL_TEMP,
                "leftover journal temp detected: file=%s "
                "age_seconds=%d %s canonical_journal=%s "
                "transaction_dir=%s. Recovery uses only the canonical "
                "journal; this temp is not used for resume. Review before "
                "manual deletion.",
                name,
                age_seconds,
                metadata,
                canonical_state,
                transaction_state,
            )
    finally:
        os.close(run_fd)


@failure_code(ExitCode.ERROR_JOURNAL)
def write_sync_journal(data):
    """Atomically persist one journal version and its directory entry."""
    validate_journal_directory()
    validate_journal_data(data)

    temporary_path = None
    try:
        fd, temporary_name = tempfile.mkstemp(
            prefix=".syno_photos_journal_",
            suffix=".tmp",
            dir=str(settings.current.run_dir),
        )
        temporary_path = Path(temporary_name)

        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(
                data,
                handle,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(temporary_path, settings.current.journal_file)
        temporary_path = None

        directory_fd = os.open(
            str(settings.current.run_dir), os.O_RDONLY | os.O_DIRECTORY
        )
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    except OSError as exc:
        raise SynoPhotosError(f"Cannot persist transaction journal: {exc}") from exc
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except OSError:
                logging.exception(
                    "Cannot remove temporary journal file: %s",
                    temporary_path,
                )


@failure_code(ExitCode.ERROR_JOURNAL)
def load_sync_journal(*, allow_rename=False):
    """Load a strictly protected journal, if one exists."""
    validate_journal_directory()

    try:
        info = settings.current.journal_file.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SynoPhotosError(f"Cannot inspect transaction journal: {exc}") from exc

    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
    ):
        raise SynoPhotosError("Unsafe transaction journal file.")

    try:
        with settings.current.journal_file.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise SynoPhotosError(f"Cannot read transaction journal: {exc}") from exc

    validate_journal_data(data)
    if data.get("workflow") == "rename" and not allow_rename:
        raise SynoPhotosError("Pending album rename. Run rename --recover first.")
    return data


def _operation_metadata(entry):
    if entry is None:
        return None
    return {key: value for key, value in entry.items() if key != "ctime_ns"}


def recovery_fingerprint(inventories):
    """Preserve the journal v2 input format independently of cache fields."""
    fields = ("size", "mtime_ns", "sha256", "device", "inode")
    inputs = {
        source: {
            name: {key: entry[key] for key in fields} for name, entry in files.items()
        }
        for source, files in inventories.items()
    }
    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@failure_code(ExitCode.ERROR_JOURNAL)
def build_sync_journal(prepared, operations):
    """Build a versioned journal for one prepared transaction."""
    transaction_id = os.urandom(16).hex()
    albums = []
    for album in prepared:
        config = album["config"]
        manifest_path = get_manifest_path(config)
        old_hash = None
        if manifest_path.exists():
            old_hash = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        albums.append(
            {
                "album_id": config["config_path"].stem,
                "manifest_path": str(manifest_path),
                "old_manifest_hash": old_hash,
                "manifest_state": "pending",
                "new_manifest": album["plan"]["manifest"],
                "inventory_hash": recovery_fingerprint(album["source_inventories"]),
            }
        )

    journal_operations = []
    for index, operation in enumerate(operations):
        journal_operations.append(
            {
                "operation_id": f"op_{index:08d}",
                "album_id": operation["album"],
                "action": operation["action"],
                "relative_path": operation["relative_path"],
                "source_root": (
                    str(operation["source_root"])
                    if operation["source_root"] is not None
                    else None
                ),
                "destination_root": str(operation["destination_root"]),
                "expected_source": _operation_metadata(operation["expected_source"]),
                "expected_destination": _operation_metadata(
                    operation["expected_destination"]
                ),
                "source_id": operation["source_id"],
                "replace": operation["replace"],
                "delete_quarantine_name": (
                    f".syno_photos_delete_{transaction_id}_{index}"
                    if operation["action"] == "delete_from_photos"
                    else None
                ),
                "replace_quarantine_name": (
                    f".syno_photos_replace_{transaction_id}_{index}"
                    if operation["action"] in ("copy_to_photos", "copy_to_uploads")
                    and operation["expected_destination"] is not None
                    else None
                ),
                "copy_temp_name": (
                    f".syno_photos_copy_{transaction_id}_{index}.tmp"
                    if operation["action"] in ("copy_to_photos", "copy_to_uploads")
                    else None
                ),
                "copy_temp_identity": None,
                "state": "planned",
            }
        )

    return {
        "format_version": SYNC_JOURNAL_VERSION,
        "transaction_id": transaction_id,
        "state": "prepared",
        "created_at": datetime.now().astimezone().isoformat(),
        "albums": albums,
        "operations": journal_operations,
    }


def set_journal_state(journal, state):
    """Change the transaction state and durably persist the journal."""
    journal["state"] = state
    write_sync_journal(journal)
