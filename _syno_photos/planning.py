"""Planning implementation."""

import logging
from pathlib import Path

from .common import (
    SynoPhotosError,
    failure_code,
)
from .exit_codes import ExitCode, warn
from .filesystem import (
    validate_operation_path,
    verify_file_metadata,
)
from .manifests import (
    create_empty_manifest,
)


def _manifest_entry(source_id, metadata):
    return {
        "source_id": source_id,
        "size": metadata["size"],
        "mtime_ns": metadata["mtime_ns"],
        "sha256": metadata["sha256"],
    }


def _plan_untracked_file(relative_path, source_entry, photos_entry, plan):
    """Plan a path that does not yet have a manifest entry."""
    if source_entry:
        source_id = source_entry["source_id"]
        metadata = source_entry["metadata"]
        if photos_entry:
            if metadata["sha256"] != photos_entry["sha256"]:
                raise SynoPhotosError(
                    "Unresolved initial conflict at: " + relative_path
                )
        else:
            plan["copy_to_photos"].append(
                {
                    "relative_path": relative_path,
                    "source_id": source_id,
                    "metadata": metadata,
                }
            )
        return _manifest_entry(source_id, metadata)

    if photos_entry:
        plan["copy_to_uploads"].append(
            {
                "relative_path": relative_path,
                "source_id": "upload",
                "metadata": photos_entry,
            }
        )
        return _manifest_entry("upload", photos_entry)

    return None


def _plan_source_owned_file(relative_path, source_id, source_entry, photos_entry, plan):
    """Plan one file owned by a primary or secondary source."""
    if source_entry is None:
        if photos_entry:
            warn(
                ExitCode.WARN_DELETE,
                "Source file deleted; Photos copy will be removed: %s",
                relative_path,
            )
            plan["delete_from_photos"].append(
                {"relative_path": relative_path, "expected": photos_entry}
            )
        return None

    metadata = source_entry["metadata"]
    if photos_entry is None or metadata["sha256"] != photos_entry["sha256"]:
        if photos_entry is not None:
            warn(
                ExitCode.WARN_CONFLICT_RESOLVED,
                "Source wins over Photos modification: %s",
                relative_path,
            )
        plan["copy_to_photos"].append(
            {
                "relative_path": relative_path,
                "source_id": source_id,
                "metadata": metadata,
            }
        )
    else:
        plan["unchanged"].append(relative_path)

    return _manifest_entry(source_id, metadata)


def _plan_upload_owned_file(relative_path, source_entry, photos_entry, old_hash, plan):
    """Plan one manifest-owned upload using Photos/upload change state."""
    upload_metadata = source_entry["metadata"] if source_entry else None
    if upload_metadata is None:
        if photos_entry:
            warn(
                ExitCode.WARN_DELETE,
                "Upload deleted; Photos copy will be removed: %s",
                relative_path,
            )
            plan["delete_from_photos"].append(
                {"relative_path": relative_path, "expected": photos_entry}
            )
        return None

    if photos_entry is None:
        plan["copy_to_photos"].append(
            {
                "relative_path": relative_path,
                "source_id": "upload",
                "metadata": upload_metadata,
            }
        )
        winner = upload_metadata
    else:
        photos_changed = photos_entry["sha256"] != old_hash
        upload_changed = upload_metadata["sha256"] != old_hash

        if photos_changed:
            winner = photos_entry
            if photos_entry["sha256"] != upload_metadata["sha256"]:
                warn(
                    ExitCode.WARN_CONFLICT_RESOLVED,
                    "Photos wins over Uploads modification: %s",
                    relative_path,
                )
                plan["copy_to_uploads"].append(
                    {
                        "relative_path": relative_path,
                        "source_id": "upload",
                        "metadata": photos_entry,
                    }
                )
        elif upload_changed:
            winner = upload_metadata
            plan["copy_to_photos"].append(
                {
                    "relative_path": relative_path,
                    "source_id": "upload",
                    "metadata": upload_metadata,
                }
            )
        else:
            winner = upload_metadata
            plan["unchanged"].append(relative_path)

    return _manifest_entry("upload", winner)


def _collect_source_paths(source_inventories):
    """Flatten inventories and reject duplicate relative-path ownership."""
    current_sources = {}
    for source_id, inventory in source_inventories.items():
        for relative_path, metadata in inventory.items():
            if relative_path in current_sources:
                raise SynoPhotosError("Relative path collision: " + relative_path)
            current_sources[relative_path] = {
                "source_id": source_id,
                "metadata": metadata,
            }
    return current_sources


def _resolve_manifest_owner(relative_path, old_entry, source_entry):
    """Retain ownership unless an upload is promoted to a configured source."""
    source_id = old_entry["source_id"]
    if source_entry and source_entry["source_id"] != source_id:
        if source_id != "upload":
            raise SynoPhotosError(
                f"File ownership changed at {relative_path}: "
                f"manifest={source_id}, current={source_entry['source_id']}"
            )
        logging.info(
            "Promoting upload to source ownership: %s (upload -> %s)",
            relative_path,
            source_entry["source_id"],
        )
        source_id = source_entry["source_id"]
    return source_id


@failure_code(ExitCode.ERROR_CONFLICT)
def build_sync_plan(manifest, source_inventories, photos_inventory):
    """Compare inventories with the manifest and return a change plan."""
    plan = {
        "copy_to_photos": [],
        "copy_to_uploads": [],
        "delete_from_photos": [],
        "unchanged": [],
    }
    new_manifest = dict(manifest)
    new_manifest["files"] = {}
    current_sources = _collect_source_paths(source_inventories)
    all_paths = sorted(
        set(manifest["files"]) | set(current_sources) | set(photos_inventory)
    )

    for relative_path in all_paths:
        old_entry = manifest["files"].get(relative_path)
        source_entry = current_sources.get(relative_path)
        photos_entry = photos_inventory.get(relative_path)

        if old_entry is None:
            manifest_entry = _plan_untracked_file(
                relative_path, source_entry, photos_entry, plan
            )
        else:
            source_id = _resolve_manifest_owner(relative_path, old_entry, source_entry)
            if source_id == "upload":
                manifest_entry = _plan_upload_owned_file(
                    relative_path,
                    source_entry,
                    photos_entry,
                    old_entry["sha256"],
                    plan,
                )
            else:
                manifest_entry = _plan_source_owned_file(
                    relative_path,
                    source_id,
                    source_entry,
                    photos_entry,
                    plan,
                )

        if manifest_entry is not None:
            new_manifest["files"][relative_path] = manifest_entry

    plan["manifest"] = new_manifest
    return plan


@failure_code(ExitCode.ERROR_CONFLICT)
def validate_initial_photos_inventory(
    source_inventories,
    photos_inventory,
    allowed_transaction_paths=None,
):
    """
    Validate overlapping files between sources and Photos
    during initial manifest creation.

    Identical files are allowed.
    Different contents at the same relative path abort.
    """

    source_files = {}
    allowed_transaction_paths = set(allowed_transaction_paths or ())

    for source_id, inventory in source_inventories.items():
        for relative_path, metadata in inventory.items():
            source_files[relative_path] = (source_id, metadata)

    for relative_path, photos_metadata in photos_inventory.items():

        if relative_path not in source_files:
            continue

        if relative_path in allowed_transaction_paths:
            continue

        source_id, source_metadata = source_files[relative_path]

        if source_metadata["sha256"] != photos_metadata["sha256"]:
            raise SynoPhotosError(
                f"Initial content conflict at {relative_path}: source "
                f"{source_id} and Photos contain different files."
            )

    return True


@failure_code(ExitCode.ERROR_CONFLICT)
def build_initial_plan(config, source_inventories, photos_inventory):
    """
    Build the initial synchronization plan without changing any files.
    """
    manifest = create_empty_manifest(config)
    plan = {
        "copy_to_photos": [],
        "copy_to_uploads": [],
    }

    source_files = {}

    for source_id, inventory in source_inventories.items():
        for relative_path, metadata in inventory.items():
            source_files[relative_path] = {
                "source_id": source_id,
                "metadata": metadata,
            }

    all_paths = sorted(set(source_files) | set(photos_inventory))

    for relative_path in all_paths:
        source_entry = source_files.get(relative_path)
        photos_entry = photos_inventory.get(relative_path)

        if source_entry and photos_entry:
            source_metadata = source_entry["metadata"]

            if source_metadata["sha256"] != photos_entry["sha256"]:
                raise SynoPhotosError(
                    f"Initial content conflict: {relative_path} contains "
                    "different files."
                )

            metadata = source_metadata
            source_id = source_entry["source_id"]

        elif source_entry:
            metadata = source_entry["metadata"]
            source_id = source_entry["source_id"]

            plan["copy_to_photos"].append(
                {
                    "relative_path": relative_path,
                    "source_id": source_id,
                }
            )

        else:
            metadata = photos_entry
            source_id = "upload"

            plan["copy_to_uploads"].append(
                {
                    "relative_path": relative_path,
                    "source_id": source_id,
                }
            )

        manifest["files"][relative_path] = {
            "source_id": source_id,
            "size": metadata["size"],
            "mtime_ns": metadata["mtime_ns"],
            "sha256": metadata["sha256"],
        }

    return plan, manifest


def build_initial_sync_operations(config, plan, manifest):
    """Convert an initial copy plan to the shared transaction contract."""
    source_info = create_empty_manifest(config)["sources"]
    photos_root = Path(config["target"])
    upload_root = Path(config["sources"][0]["upload"])
    album_id = config["config_path"].stem
    operations = []

    for item in plan["copy_to_photos"]:
        relative_path = item["relative_path"]
        source_id = item["source_id"]
        operations.append(
            {
                "action": "copy_to_photos",
                "album": album_id,
                "source_id": source_id,
                "relative_path": relative_path,
                "source_root": Path(source_info[source_id]["path"]),
                "destination_root": photos_root,
                "expected_source": manifest["files"][relative_path],
                "expected_destination": None,
                "replace": False,
            }
        )

    for item in plan["copy_to_uploads"]:
        relative_path = item["relative_path"]
        operations.append(
            {
                "action": "copy_to_uploads",
                "album": album_id,
                "source_id": "upload",
                "relative_path": relative_path,
                "source_root": photos_root,
                "destination_root": upload_root,
                "expected_source": manifest["files"][relative_path],
                "expected_destination": None,
                "replace": False,
            }
        )

    return operations


def build_initial_recovery_inventories(
    config,
    source_inventories,
    photos_inventory,
    operations,
):
    """Exclude transaction destinations from initial input fingerprints."""
    inventories = {
        source_id: dict(inventory)
        for source_id, inventory in source_inventories.items()
    }
    photos_inputs = dict(photos_inventory)
    manifest_sources = create_empty_manifest(config)["sources"]
    source_ids_by_root = {
        Path(entry["path"]): source_id for source_id, entry in manifest_sources.items()
    }
    photos_root = Path(config["target"])

    for operation in operations:
        if operation["expected_destination"] is not None:
            continue
        relative_path = operation["relative_path"]
        destination_root = Path(operation["destination_root"])
        if destination_root == photos_root:
            photos_inputs.pop(relative_path, None)
        source_id = source_ids_by_root.get(destination_root)
        if source_id is not None:
            inventories[source_id].pop(relative_path, None)

    inventories["_initial_photos"] = photos_inputs
    return inventories


def _require_inventory_entry(inventory, relative_path, description):
    entry = inventory.get(relative_path)
    if entry is None:
        raise SynoPhotosError(
            f"Missing inventory entry for {description}: {relative_path}"
        )
    return entry


def _build_copy_to_photos_operations(album):
    config = album["config"]
    source_roots = {
        source_id: Path(source_info["path"])
        for source_id, source_info in album["manifest"]["sources"].items()
    }
    source_inventories = album["source_inventories"]
    photos_inventory = album["photos_inventory"]
    operations = []

    for item in album["plan"]["copy_to_photos"]:
        relative_path = item["relative_path"]
        source_id = item["source_id"]
        expected_source = item["metadata"]
        if source_id not in source_roots:
            raise SynoPhotosError(f"Unknown source ID in copy_to_photos: {source_id}")
        source_inventory = source_inventories.get(source_id)
        if source_inventory is None:
            raise SynoPhotosError(f"Missing source inventory: {source_id}")
        if (
            _require_inventory_entry(
                source_inventory, relative_path, f"source {source_id}"
            )
            != expected_source
        ):
            raise SynoPhotosError(
                f"Source inventory differs from sync plan: {relative_path}"
            )

        expected_destination = photos_inventory.get(relative_path)
        operations.append(
            {
                "action": "copy_to_photos",
                "album": config["config_path"].stem,
                "source_id": source_id,
                "relative_path": relative_path,
                "source_root": source_roots[source_id],
                "destination_root": Path(config["target"]),
                "expected_source": expected_source,
                "expected_destination": expected_destination,
                "replace": expected_destination is not None,
            }
        )
    return operations


def _build_copy_to_upload_operations(album):
    config = album["config"]
    source_roots = {
        source_id: Path(source_info["path"])
        for source_id, source_info in album["manifest"]["sources"].items()
    }
    source_inventories = album["source_inventories"]
    photos_inventory = album["photos_inventory"]
    upload_inventory = source_inventories.get("upload")
    if album["plan"]["copy_to_uploads"] and upload_inventory is None:
        raise SynoPhotosError("Missing upload inventory.")

    operations = []
    for item in album["plan"]["copy_to_uploads"]:
        relative_path = item["relative_path"]
        expected_source = item["metadata"]
        if (
            _require_inventory_entry(photos_inventory, relative_path, "Photos")
            != expected_source
        ):
            raise SynoPhotosError(
                f"Photos inventory differs from sync plan: {relative_path}"
            )
        expected_destination = upload_inventory.get(relative_path)
        operations.append(
            {
                "action": "copy_to_uploads",
                "album": config["config_path"].stem,
                "source_id": "upload",
                "relative_path": relative_path,
                "source_root": Path(config["target"]),
                "destination_root": source_roots["upload"],
                "expected_source": expected_source,
                "expected_destination": expected_destination,
                "replace": expected_destination is not None,
            }
        )
    return operations


def _build_delete_from_photos_operations(album):
    config = album["config"]
    photos_inventory = album["photos_inventory"]
    operations = []
    for item in album["plan"]["delete_from_photos"]:
        relative_path = item["relative_path"]
        expected_destination = item["expected"]
        if (
            _require_inventory_entry(
                photos_inventory, relative_path, "Photos deletion target"
            )
            != expected_destination
        ):
            raise SynoPhotosError(
                f"Photos inventory differs from deletion plan: " f"{relative_path}"
            )
        operations.append(
            {
                "action": "delete_from_photos",
                "album": config["config_path"].stem,
                "source_id": None,
                "relative_path": relative_path,
                "source_root": None,
                "destination_root": Path(config["target"]),
                "expected_source": None,
                "expected_destination": expected_destination,
                "replace": False,
            }
        )
    return operations


@failure_code(ExitCode.ERROR_INVENTORY)
def build_sync_operations(prepared):
    """Flatten prepared plans into file operations without modifying files."""
    operations = []
    for album in prepared:
        operations.extend(_build_copy_to_photos_operations(album))
        operations.extend(_build_copy_to_upload_operations(album))
        operations.extend(_build_delete_from_photos_operations(album))

    logging.info(
        "Built synchronization operations: "
        "%d copy to Photos, %d copy to Uploads, %d deletions.",
        sum(1 for op in operations if op["action"] == "copy_to_photos"),
        sum(1 for op in operations if op["action"] == "copy_to_uploads"),
        sum(1 for op in operations if op["action"] == "delete_from_photos"),
    )

    return operations


def _validate_operation_destination(operation):
    relative_path = operation["relative_path"]
    destination = validate_operation_path(
        operation["destination_root"], relative_path, allow_missing_leaf=True
    )
    expected = operation["expected_destination"]
    if expected is None:
        if destination.exists() or destination.is_symlink():
            raise SynoPhotosError(
                f"Destination appeared after inventory: {destination}"
            )
    else:
        verify_file_metadata(destination, expected)
    return destination


def _validate_operation_source(operation):
    relative_path = operation["relative_path"]
    source_root = operation["source_root"]
    expected_source = operation["expected_source"]
    action = operation["action"]
    if source_root is None or expected_source is None:
        raise SynoPhotosError(
            "Copy operation has incomplete source information: " f"{relative_path}"
        )
    source = validate_operation_path(
        source_root, relative_path, allow_missing_leaf=False
    )
    verify_file_metadata(source, expected_source)
    if action == "copy_to_photos" and operation["source_id"] is None:
        raise SynoPhotosError(f"copy_to_photos has no source ID: {relative_path}")
    if action == "copy_to_uploads" and operation["source_id"] != "upload":
        raise SynoPhotosError(
            "copy_to_uploads has an invalid source ID: " f"{relative_path}"
        )
    return source


def _validate_sync_operation(operation):
    action = operation["action"]
    relative_path = operation["relative_path"]
    expected_source = operation["expected_source"]
    expected_destination = operation["expected_destination"]
    if action not in (
        "copy_to_photos",
        "copy_to_uploads",
        "delete_from_photos",
    ):
        raise SynoPhotosError(f"Unknown synchronization action: {action}")

    logging.info("Validating %s: %s (%s)", action, relative_path, operation["album"])
    destination = _validate_operation_destination(operation)

    source = None
    if action == "delete_from_photos":
        if operation["source_root"] is not None or expected_source is not None:
            raise SynoPhotosError(
                f"Deletion operation unexpectedly has a source: " f"{relative_path}"
            )
        if expected_destination is None:
            raise SynoPhotosError(
                "Deletion operation has no expected destination: " f"{relative_path}"
            )
    else:
        source = _validate_operation_source(operation)

    return {
        "operation": operation,
        "source": source,
        "destination": destination,
    }


@failure_code(ExitCode.ERROR_INTEGRITY)
def validate_sync_operations(operations):
    """Validate every operation before any filesystem change."""
    validated = [_validate_sync_operation(operation) for operation in operations]

    logging.info(
        "Synchronization operation validation successful: %d operation(s).",
        len(validated),
    )

    return validated
