"""Manifests implementation."""

import json
import os
import shutil
import stat
import tempfile
from datetime import datetime
from pathlib import Path

from . import settings
from .common import (
    MANIFEST_BACKUP_SUFFIX,
    MANIFEST_DIR_MODE,
    MANIFEST_FILE_MODE,
    MANIFEST_SUFFIX,
    MANIFEST_TEMP_PREFIX,
    VERSION,
    SynoPhotosError,
    failure_code,
)
from .exit_codes import ExitCode
from .filesystem import (
    safe_component,
)


def get_manifest_path(config):
    """
    Return the manifest path for an album.

    The technical config filename is used, not the album display name.
    """

    config_path = config["config_path"]

    return settings.current.manifest_dir / (config_path.stem + MANIFEST_SUFFIX)


def create_empty_manifest(config):
    """
    Create a new empty manifest structure for an album.
    Secondary source IDs are assigned sequentially.
    """

    primary = config["sources"][0]

    sources = {
        "primary": {
            "kind": "primary",
            "project": str(primary["project"]),
            "path": str(primary["source"]),
        },
        "upload": {
            "kind": "upload",
            "project": str(primary["project"]),
            "path": str(primary["upload"]),
        },
    }

    next_secondary_id = 1

    for item in config["sources"][1:]:
        source_id = f"secondary_{next_secondary_id:03d}"

        sources[source_id] = {
            "kind": "secondary",
            "project": str(item["project"]),
            "path": str(item["source"]),
        }

        next_secondary_id += 1

    return {
        "version": VERSION,
        "album": config["name"],
        "updated_at": datetime.now().astimezone().isoformat(),
        "next_secondary_id": next_secondary_id,
        "sources": sources,
        "files": {},
    }


@failure_code(ExitCode.ERROR_MANIFEST)
def validate_manifest_storage(path):
    """
    Verify ownership, permissions and file types
    of the manifest directory and an existing manifest.
    """

    directory = path.parent

    try:
        directory_info = directory.lstat()
    except OSError as exc:
        raise SynoPhotosError(
            f"Cannot inspect manifest directory {directory}: {exc}"
        ) from exc

    if not stat.S_ISDIR(directory_info.st_mode):
        raise SynoPhotosError(f"Manifest path is not a directory: {directory}")

    if directory_info.st_uid != 0:
        raise SynoPhotosError(f"Manifest directory must be owned by root: {directory}")

    if stat.S_IMODE(directory_info.st_mode) != MANIFEST_DIR_MODE:
        raise SynoPhotosError(f"Manifest directory must have mode 0700: {directory}")

    if not path.exists() and not path.is_symlink():
        return

    try:
        file_info = path.lstat()
    except OSError as exc:
        raise SynoPhotosError(f"Cannot inspect manifest {path}: {exc}") from exc

    if not stat.S_ISREG(file_info.st_mode):
        raise SynoPhotosError(f"Manifest must be a regular file, not a symlink: {path}")

    if file_info.st_uid != 0:
        raise SynoPhotosError(f"Manifest must be owned by root: {path}")

    if stat.S_IMODE(file_info.st_mode) != MANIFEST_FILE_MODE:
        raise SynoPhotosError(f"Manifest must have mode 0600: {path}")


def _validate_manifest_envelope(data, path):
    if not isinstance(data, dict):
        raise SynoPhotosError(f"Manifest root must be an object: {path}")
    if data.get("version") != VERSION:
        raise SynoPhotosError(f"Unsupported manifest version in {path}.")
    if not isinstance(data.get("album"), str):
        raise SynoPhotosError(f"Invalid album name in manifest: {path}")
    if not isinstance(data.get("updated_at"), str):
        raise SynoPhotosError(f"Invalid updated_at field in manifest: {path}")
    next_id = data.get("next_secondary_id")
    if not isinstance(next_id, int) or isinstance(next_id, bool) or next_id < 1:
        raise SynoPhotosError(f"Invalid next_secondary_id in manifest: {path}")
    if not isinstance(data.get("sources"), dict):
        raise SynoPhotosError(f"Invalid sources section in manifest: {path}")
    if not isinstance(data.get("files"), dict):
        raise SynoPhotosError(f"Invalid files section in manifest: {path}")
    if "primary" not in data["sources"]:
        raise SynoPhotosError(f"Primary source missing in manifest: {path}")
    if "upload" not in data["sources"]:
        raise SynoPhotosError(f"Upload source missing in manifest: {path}")
    return data


@failure_code(ExitCode.ERROR_MANIFEST)
def load_manifest(path):
    """Load a manifest and validate its basic structure without recovery."""
    validate_manifest_storage(path)
    if not path.exists():
        backup_path = Path(str(path) + MANIFEST_BACKUP_SUFFIX)
        if backup_path.exists():
            raise SynoPhotosError(
                f"Manifest is missing but backup exists: {path}. "
                "Manual review required."
            )
        raise SynoPhotosError(f"Manifest does not exist: {path}. Run init explicitly.")
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise SynoPhotosError(f"Cannot read manifest {path}: {exc}") from exc
    return _validate_manifest_envelope(data, path)


def _secondary_manifest_entries(sources):
    secondary_entries = {}
    secondary_id_numbers = {}
    for source_id, entry in sources.items():
        if source_id in ("primary", "upload"):
            continue

        if not isinstance(source_id, str) or not source_id.startswith("secondary_"):
            raise SynoPhotosError(f"Unknown source ID in manifest: {source_id}")

        suffix = source_id[len("secondary_") :]

        if len(suffix) < 3 or any(
            character not in "0123456789" for character in suffix
        ):
            raise SynoPhotosError(f"Invalid secondary source ID: {source_id}")

        number = int(suffix)

        if number in secondary_id_numbers.values():
            raise SynoPhotosError(f"Duplicate secondary source ID number: {number}")

        secondary_id_numbers[source_id] = number

        if not isinstance(entry, dict):
            raise SynoPhotosError(f"Invalid source entry: {source_id}")

        if entry.get("kind") != "secondary":
            raise SynoPhotosError(f"Invalid source kind: {source_id}")

        source_path = entry.get("path")

        if not isinstance(source_path, str):
            raise SynoPhotosError(f"Invalid source path: {source_id}")

        if source_path in secondary_entries:
            raise SynoPhotosError(f"Duplicate secondary source path: {source_path}")

        secondary_entries[source_path] = source_id
    return secondary_entries, secondary_id_numbers


def _configured_secondary_sources(configured, secondary_entries, path):
    configured_paths = {str(item["source"]): item for item in configured[1:]}
    if set(secondary_entries) != set(configured_paths):
        raise SynoPhotosError(
            f"Secondary source configuration differs from manifest: {path}. "
            "Use add-source or remove-source."
        )
    return configured_paths


def _validate_secondary_metadata(sources, secondary_entries, configured_paths):
    for source_path, source_id in secondary_entries.items():
        item = configured_paths[source_path]
        expected = {
            "kind": "secondary",
            "project": str(item["project"]),
            "path": str(item["source"]),
        }

        if sources[source_id] != expected:
            raise SynoPhotosError(f"Secondary source metadata differs: {source_id}")


def _validate_secondary_id_counter(secondary_id_numbers, next_id):
    for source_id, number in secondary_id_numbers.items():
        if number < 1 or number >= next_id:
            raise SynoPhotosError(
                f"Secondary source ID exceeds allocation counter: {source_id}"
            )


def validate_manifest_sources(manifest, config, path):
    """Check manifest sources against the current configuration."""
    sources = manifest["sources"]
    configured = config["sources"]
    primary = configured[0]
    expected_primary = {
        "kind": "primary",
        "project": str(primary["project"]),
        "path": str(primary["source"]),
    }
    expected_upload = {
        "kind": "upload",
        "project": str(primary["project"]),
        "path": str(primary["upload"]),
    }
    if sources.get("primary") != expected_primary:
        raise SynoPhotosError(f"Primary source differs from manifest: {path}")
    if sources.get("upload") != expected_upload:
        raise SynoPhotosError(f"Upload directory differs from manifest: {path}")

    secondary_entries, secondary_ids = _secondary_manifest_entries(sources)
    configured_paths = _configured_secondary_sources(
        configured, secondary_entries, path
    )
    _validate_secondary_metadata(sources, secondary_entries, configured_paths)
    next_id = manifest["next_secondary_id"]
    _validate_secondary_id_counter(secondary_ids, next_id)
    return True


def _validate_manifest_relative_path(relative_path, path):
    if not isinstance(relative_path, str) or not relative_path:
        raise SynoPhotosError(f"Invalid relative file path in manifest: {path}")
    if relative_path.startswith("/"):
        raise SynoPhotosError(f"Absolute file path in manifest: {relative_path}")
    parts = relative_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise SynoPhotosError(f"Invalid relative file path: {relative_path}")
    for part in parts:
        safe_component(part, "manifest file path")
    if "@eaDir" in parts or ".DS_Store" in parts:
        raise SynoPhotosError(f"Excluded path found in manifest: {relative_path}")


def _validate_manifest_file_metadata(relative_path, entry, sources):
    if not isinstance(entry, dict):
        raise SynoPhotosError(f"Invalid file entry: {relative_path}")
    source_id = entry.get("source_id")
    if source_id not in sources:
        raise SynoPhotosError(f"Unknown source ID in file entry: {relative_path}")
    size = entry.get("size")
    mtime_ns = entry.get("mtime_ns")
    sha256 = entry.get("sha256")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise SynoPhotosError(f"Invalid file size: {relative_path}")
    if not isinstance(mtime_ns, int) or isinstance(mtime_ns, bool) or mtime_ns < 0:
        raise SynoPhotosError(f"Invalid file mtime_ns: {relative_path}")
    if (
        not isinstance(sha256, str)
        or len(sha256) != 64
        or any(c not in "0123456789abcdef" for c in sha256)
    ):
        raise SynoPhotosError(f"Invalid SHA-256 hash: {relative_path}")


def _validate_manifest_file_entry(relative_path, entry, sources, path):
    _validate_manifest_relative_path(relative_path, path)
    _validate_manifest_file_metadata(relative_path, entry, sources)


def validate_manifest_files(manifest, path):
    """Validate file paths and metadata stored in a manifest."""
    sources = manifest["sources"]
    for relative_path, entry in manifest["files"].items():
        _validate_manifest_file_entry(relative_path, entry, sources, path)
    return True


@failure_code(ExitCode.ERROR_MANIFEST)
def validate_manifest_candidate(config, manifest):
    """
    Validate a manifest before it is written to disk.
    """
    if not isinstance(manifest, dict):
        raise SynoPhotosError("Invalid manifest candidate.")

    if manifest.get("version") != VERSION:
        raise SynoPhotosError("Invalid manifest version.")

    if manifest.get("album") != config["name"]:
        raise SynoPhotosError("Manifest album name mismatch.")

    if not isinstance(manifest.get("updated_at"), str):
        raise SynoPhotosError("Invalid manifest timestamp.")

    next_id = manifest.get("next_secondary_id")

    if not isinstance(next_id, int) or isinstance(next_id, bool) or next_id < 1:
        raise SynoPhotosError("Invalid next_secondary_id.")

    if not isinstance(manifest.get("sources"), dict):
        raise SynoPhotosError("Invalid manifest sources.")

    if not isinstance(manifest.get("files"), dict):
        raise SynoPhotosError("Invalid manifest files.")

    manifest_path = get_manifest_path(config)

    validate_manifest_sources(
        manifest,
        config,
        manifest_path,
    )

    validate_manifest_files(
        manifest,
        manifest_path,
    )

    return True


@failure_code(ExitCode.ERROR_MANIFEST)
def load_validated_manifest(config):
    """
    Load a manifest and validate its complete structure
    against the current album configuration.
    """

    path = get_manifest_path(config)

    manifest = load_manifest(path)

    if manifest["album"] != config["name"]:
        raise SynoPhotosError(
            f"Album name differs between configuration and manifest: {path}"
        )

    validate_manifest_sources(manifest, config, path)

    validate_manifest_files(manifest, path)

    return manifest


def _write_manifest_temporary(path, manifest):
    fd, temp_name = tempfile.mkstemp(
        prefix=MANIFEST_TEMP_PREFIX, suffix=".tmp", dir=str(path.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), MANIFEST_FILE_MODE)
            json.dump(
                manifest,
                handle,
                indent=2,
                ensure_ascii=False,
                sort_keys=True,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        _remove_temporary_file(temp_path)
        raise
    return temp_path


def _write_manifest_backup_temporary(path):
    fd, backup_temp_name = tempfile.mkstemp(
        prefix=MANIFEST_TEMP_PREFIX,
        suffix=".bak.tmp",
        dir=str(path.parent),
    )
    backup_temp_path = Path(backup_temp_name)
    try:
        with path.open("rb") as source:
            with os.fdopen(fd, "wb") as destination:
                os.fchmod(destination.fileno(), MANIFEST_FILE_MODE)
                shutil.copyfileobj(source, destination)
                destination.flush()
                os.fsync(destination.fileno())
    except Exception:
        _remove_temporary_file(backup_temp_path)
        raise
    return backup_temp_path


def _remove_temporary_file(path):
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


def _persist_manifest_directory(path):
    directory_fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


@failure_code(ExitCode.ERROR_MANIFEST)
def save_manifest(config, manifest):
    """Atomically save a manifest and retain its previous valid version."""
    path = get_manifest_path(config)
    backup_path = Path(str(path) + MANIFEST_BACKUP_SUFFIX)
    validate_manifest_candidate(config, manifest)
    if not path.parent.is_dir():
        raise SynoPhotosError(f"Manifest directory does not exist: {path.parent}")
    if path.exists():
        # Never back up an invalid current manifest.
        load_validated_manifest(config)
    elif backup_path.exists():
        raise SynoPhotosError(
            f"Manifest is missing but backup exists: {path}. " "Manual review required."
        )

    temp_path = None
    backup_temp_path = None
    try:
        temp_path = _write_manifest_temporary(path, manifest)
        if path.exists():
            backup_temp_path = _write_manifest_backup_temporary(path)
            os.replace(backup_temp_path, backup_path)
            backup_temp_path = None

        os.replace(temp_path, path)
        temp_path = None
        _persist_manifest_directory(path)
        os.chmod(path, MANIFEST_FILE_MODE)
    except OSError as exc:
        raise SynoPhotosError(f"Cannot save manifest {path}: {exc}") from exc
    finally:
        for temporary_path in (temp_path, backup_temp_path):
            _remove_temporary_file(temporary_path)
