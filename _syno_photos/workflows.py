"""Workflows implementation."""

import logging
import os
import shlex
from itertools import chain
from pathlib import Path

from . import local_quarantine as local
from . import settings, verification_cache
from .common import (
    MANIFEST_BACKUP_SUFFIX,
    SynoPhotosError,
    failure_code,
)
from .config import (
    discover_configs,
    load_config,
    validate_all_configs,
    validate_new_album,
)
from .execution import (
    commit_sync_manifests,
    execute_sync_operations,
)
from .exit_codes import ExitCode, warn
from .filesystem import (
    verify_file_metadata,
)
from .inventory import (
    inventory_all_sources,
    inventory_directory,
    inventory_initial_state,
    is_excluded_file,
    prepare_sync_all,
)
from .journal_store import (
    build_sync_journal,
    load_sync_journal,
    set_journal_state,
)
from .manifests import (
    get_manifest_path,
    load_validated_manifest,
    validate_manifest_candidate,
)
from .planning import (
    build_initial_plan,
    build_initial_recovery_inventories,
    build_initial_sync_operations,
    build_sync_operations,
    validate_sync_operations,
)
from .transaction_state import (
    check_transaction_paths,
    cleanup_transaction_backups,
    finish_transaction,
    resume_rollback,
    resume_sync_journal,
    rollback_sync_journal,
    stage_transaction_backups,
)
from .verification import VerificationRun


@failure_code(ExitCode.ERROR_CLEANUP)
def _clear_terminal_sync_journal(journal, dry_run):
    if journal is None:
        return
    if journal["state"] not in ("complete", "rolled_back"):
        warn(
            ExitCode.WARN_RECOVERY,
            "Interrupted transaction will be reconciled from its journal.",
        )
        return
    if dry_run:
        logging.info(
            "DRY RUN: terminal transaction journal and backups left untouched."
        )
        return

    cleanup_transaction_backups(journal)
    settings.current.journal_file.unlink()
    directory_fd = os.open(str(settings.current.run_dir), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


@failure_code(ExitCode.ERROR_JOURNAL)
def _reject_initialize_journal(journal):
    if (
        journal is not None
        and journal["state"] not in ("complete", "rolled_back")
        and journal.get("workflow") == "initialize"
    ):
        identifier = journal.get("initialization_album_id")
        if not isinstance(identifier, str) or not identifier:
            raise SynoPhotosError("Interrupted initialization has no album ID.")
        command = shlex.join(["init", "--album", identifier])
        raise SynoPhotosError(
            f"An interrupted album initialization must be resumed with {command}"
        )


@failure_code(ExitCode.ERROR_TRANSACTION)
def _run_sync_transaction(prepared, operations, validated_operations):
    """Run synchronization operations, commit manifests, and clean state."""
    journal = build_sync_journal(prepared, operations)
    stage_transaction_backups(prepared, operations, journal)
    set_journal_state(journal, "running")

    try:
        completed = execute_sync_operations(
            validated_operations, dry_run=False, journal=journal
        )
        set_journal_state(journal, "committing")
        committed = commit_sync_manifests(prepared, journal=journal)
    except Exception as exc:
        try:
            if journal["state"] not in ("complete", "rolled_back"):
                rollback_sync_journal(journal)
        except Exception as rollback_exc:
            raise SynoPhotosError(
                f"Synchronization failed: {exc}; rollback is incomplete: "
                f"{rollback_exc}",
                ExitCode.ERROR_ROLLBACK,
            ) from exc
        raise

    # Cleanup is post-commit and resumable from the committed journal.
    finish_transaction(journal)
    logging.info(
        "Synchronization completed: %d operations, %d manifests committed.",
        completed,
        len(committed),
    )
    return completed


def _finish_interrupted_rollback(journal, configs):
    warn(
        ExitCode.WARN_RECOVERY,
        "Recovering %s transaction without starting new work.",
        journal["state"],
    )
    resume_rollback(journal, configs)
    _clear_terminal_sync_journal(journal, dry_run=False)
    logging.info("Rollback verified. Run the command again to start new work.")


def _cleanup_pending(journal):
    # A power loss can separate the final manifest record and cleaning_up.
    return journal["state"] == "cleaning_up" or (
        journal["state"] == "committing"
        and all(album["manifest_state"] == "committed" for album in journal["albums"])
    )


def _resume_sync_recovery(journal, dry_run):
    if dry_run:
        raise SynoPhotosError(
            "Dry-run cannot perform recovery.", ExitCode.ERROR_RECOVERY
        )
    # Loading a manifest here could prevent recovery of a missing manifest.
    config_paths = {path.stem: path for path in discover_configs()}
    try:
        configs = [
            load_config(config_paths[item["album_id"]]) for item in journal["albums"]
        ]
    except (KeyError, TypeError, SynoPhotosError, OSError) as exc:
        raise SynoPhotosError(
            f"Cannot load recovery configuration: {exc}",
            (
                ExitCode.ERROR_CLEANUP
                if _cleanup_pending(journal)
                else ExitCode.ERROR_ROLLBACK
            ),
        ) from exc
    if _cleanup_pending(journal):
        _resume_cleanup(journal, configs)
        return
    _finish_interrupted_rollback(journal, configs)


@failure_code(ExitCode.ERROR_CLEANUP)
def _resume_cleanup(journal, configs):
    check_transaction_paths(journal, configs)
    warn(ExitCode.WARN_RECOVERY, "Resuming committed cleanup only.")
    finish_transaction(journal)


def _check_resume_files(journal):
    """Never replay an older plan that would modify an excluded file."""
    operations = (op["relative_path"] for op in journal["operations"])
    entries = (
        path for album in journal["albums"] for path in album["new_manifest"]["files"]
    )
    try:
        excluded = any(
            is_excluded_file(Path(path).name) for path in chain(operations, entries)
        )
    except (KeyError, TypeError) as exc:
        raise SynoPhotosError(
            "Invalid transaction file list.", ExitCode.ERROR_JOURNAL
        ) from exc
    if excluded:
        raise SynoPhotosError(
            "Pending transaction includes a file now excluded from sync. "
            "Finish recovery with the previous version before upgrading.",
            ExitCode.ERROR_RECOVERY,
        )


def _manifests_unchanged(prepared):
    """Check the complete plan and revalidate the on-disk snapshot before skipping."""
    unchanged = True
    for album in prepared:
        if album["plan"]["manifest"] != album["manifest"]:
            unchanged = False
        config = album["config"]
        if load_validated_manifest(config) != album["manifest"]:
            raise SynoPhotosError(
                f"Manifest changed during synchronization: {get_manifest_path(config)}",
                ExitCode.ERROR_MANIFEST,
            )
    return unchanged


def synchronize_all(dry_run=False, full_check=False):
    """Validate and synchronize all configured albums as one transaction."""
    logging.info("Starting synchronization of all albums.")
    existing_journal = load_sync_journal()
    _reject_initialize_journal(existing_journal)
    if existing_journal and not dry_run:
        for item in existing_journal["albums"]:
            if not isinstance(item.get("album_id"), str):
                raise SynoPhotosError(
                    "Missing recovery album ID.", ExitCode.ERROR_JOURNAL
                )
            verification_cache.invalidate_if_present(item["album_id"])
    if existing_journal and (
        existing_journal["state"] in ("prepared", "rolling_back")
        or _cleanup_pending(existing_journal)
    ):
        _resume_sync_recovery(existing_journal, dry_run)
        return 0
    _clear_terminal_sync_journal(existing_journal, dry_run)
    configs = validate_all_configs()
    unfinished_journal = existing_journal is not None and existing_journal[
        "state"
    ] not in ("complete", "rolled_back")

    if unfinished_journal:
        _check_resume_files(existing_journal)

    # Inventory and operation validation remain a read-only preflight.
    verification = VerificationRun(
        settings.current.verification, full_check or bool(existing_journal)
    )
    prepared = prepare_sync_all(configs=configs, scan=verification.scan)
    logging.info(
        "Verification completed: %d albums, %d cached, %d fully verified.",
        len(prepared),
        verification.hits,
        len(prepared) - verification.hits,
    )
    if unfinished_journal:
        if dry_run:
            raise SynoPhotosError(
                "Dry-run cannot reconcile an unfinished transaction journal.",
                ExitCode.ERROR_RECOVERY,
            )
        return resume_sync_journal(existing_journal, prepared)

    operations = build_sync_operations(prepared)
    validated_operations = validate_sync_operations(operations)
    local.preflight(operations)
    if dry_run:
        logging.info(
            "Dry-run completed. %d operations planned; no changes made.",
            len(validated_operations),
        )
        return len(validated_operations)

    if _manifests_unchanged(prepared) and not operations:
        logging.info("No media or manifest changes detected. Skipping transaction.")
        logging.info("Synchronization completed: 0 operations, 0 manifests committed.")
        count = 0
    else:
        verification.before_transaction(prepared)
        count = _run_sync_transaction(prepared, operations, validated_operations)
    verification.finish()
    return count


@failure_code(ExitCode.ERROR_MANIFEST)
def _validate_initial_manifest_paths(config):
    manifest_path = get_manifest_path(config)
    backup_path = manifest_path.with_name(manifest_path.name + MANIFEST_BACKUP_SUFFIX)
    if manifest_path.exists():
        raise SynoPhotosError(
            f"Manifest already exists: {manifest_path}", ExitCode.ERROR_MANIFEST
        )
    if backup_path.exists():
        raise SynoPhotosError(
            "Manifest backup already exists without current manifest: "
            f"{backup_path}. Manual review required.",
            ExitCode.ERROR_MANIFEST,
        )


def _initial_copy_operations(sync_operations):
    return [
        (
            Path(item["source_root"]) / item["relative_path"],
            Path(item["destination_root"]) / item["relative_path"],
            item["expected_source"],
        )
        for item in sync_operations
    ]


@failure_code(ExitCode.ERROR_DIRECTORY)
def _validate_initial_destination_parent(destination):
    if destination.parent.exists():
        return
    parent = destination.parent
    while parent != parent.parent:
        if parent.exists():
            if parent.is_symlink() or not parent.is_dir():
                raise SynoPhotosError(f"Invalid destination parent: {parent}")
            break
        parent = parent.parent


@failure_code(ExitCode.ERROR_COPY)
def _preflight_initial_copies(operations):
    for source, destination, expected in operations:
        verify_file_metadata(source, expected)
        if source.is_symlink() or not source.is_file():
            raise SynoPhotosError(f"Copy source is missing or invalid: {source}")
        if destination.exists() or destination.is_symlink():
            raise SynoPhotosError(f"Copy destination already exists: {destination}")
        _validate_initial_destination_parent(destination)


def _log_initial_dry_run(operations, manifest):
    logging.info("DRY RUN: initialisation plan")
    for source, destination, _expected in operations:
        logging.info("DRY RUN: copy %s -> %s", source, destination)
    logging.info("DRY RUN: manifest would contain %d files.", len(manifest["files"]))


@failure_code(ExitCode.ERROR_TRANSACTION)
def _prepare_initial_transaction(config, manifest, sync_operations, inventory_state):
    source_inventories = inventory_state["sources"]
    photos_inventory = inventory_state["photos"]
    prepared = [
        {
            "config": config,
            "plan": {"manifest": manifest},
            "source_inventories": build_initial_recovery_inventories(
                config,
                source_inventories,
                photos_inventory,
                sync_operations,
            ),
        }
    ]
    verification_cache.invalidate_if_present(config["config_path"].stem)
    journal = build_sync_journal(prepared, sync_operations)
    journal["workflow"] = "initialize"
    journal["initialization_album_id"] = config["config_path"].stem
    stage_transaction_backups(prepared, sync_operations, journal)
    set_journal_state(journal, "running")
    return prepared, journal


@failure_code(ExitCode.ERROR_TRANSACTION)
def _run_initial_transaction(prepared, validated, journal):
    try:
        execute_sync_operations(validated, journal=journal)
        set_journal_state(journal, "committing")
        commit_sync_manifests(prepared, journal=journal)
    except Exception as exc:
        try:
            if journal["state"] not in ("complete", "rolled_back"):
                rollback_sync_journal(journal)
        except Exception as rollback_exc:
            raise SynoPhotosError(
                "Initialization failed and rollback is incomplete: " f"{rollback_exc}",
                ExitCode.ERROR_ROLLBACK,
            ) from rollback_exc
        raise exc


def execute_initial_plan(config, plan, manifest, dry_run=False, inventory_state=None):
    """Preflight and execute an initial copy plan without deleting files."""
    _validate_initial_manifest_paths(config)
    validate_manifest_candidate(config, manifest)
    sync_operations = build_initial_sync_operations(config, plan, manifest)
    operations = _initial_copy_operations(sync_operations)
    _preflight_initial_copies(operations)
    local.preflight(sync_operations)
    if dry_run:
        _log_initial_dry_run(operations, manifest)
        return

    validated = validate_sync_operations(sync_operations)
    if inventory_state is None:
        inventory_state = {
            "sources": inventory_all_sources(config),
            "photos": inventory_directory(config["target"]),
        }
    prepared, journal = _prepare_initial_transaction(
        config, manifest, sync_operations, inventory_state
    )
    _run_initial_transaction(prepared, validated, journal)
    finish_transaction(journal)
    logging.info(
        "Initialisation completed: %s (%d files).",
        config["name"],
        len(manifest["files"]),
    )


@failure_code(ExitCode.ERROR_CLEANUP)
def _clear_terminal_init_journal(journal, dry_run):
    if dry_run:
        return
    cleanup_transaction_backups(journal)
    settings.current.journal_file.unlink()
    directory_fd = os.open(str(settings.current.run_dir), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


@failure_code(ExitCode.ERROR_RECOVERY)
def _resume_interrupted_initialization(config, identifier, journal, dry_run):
    if journal is None or journal["state"] in ("complete", "rolled_back"):
        return False
    if dry_run:
        raise SynoPhotosError(
            "Dry-run cannot reconcile an unfinished initialization journal."
        )
    if (
        journal.get("workflow") != "initialize"
        or journal.get("initialization_album_id") != identifier
    ):
        raise SynoPhotosError(
            "An unfinished transaction journal belongs to another operation."
        )

    verification_cache.invalidate_if_present(identifier)
    if _cleanup_pending(journal):
        _resume_cleanup(journal, [config])
        return True
    if journal["state"] in ("prepared", "rolling_back"):
        _finish_interrupted_rollback(journal, [config])
        return True

    _check_resume_files(journal)
    warn(ExitCode.WARN_RECOVERY, "Resuming interrupted initialization.")
    transaction_paths = {
        operation["relative_path"]
        for operation in journal["operations"]
        if operation["action"] in ("copy_to_photos", "copy_to_uploads")
    }
    source_inventories, photos_inventory = inventory_initial_state(
        config, allowed_transaction_paths=transaction_paths
    )
    prepared = [
        {
            "config": config,
            "plan": {"manifest": {}},
            "source_inventories": build_initial_recovery_inventories(
                config,
                source_inventories,
                photos_inventory,
                journal["operations"],
            ),
        }
    ]
    resume_sync_journal(journal, prepared)
    return True


def _handle_existing_init_journal(config, identifier, journal, dry_run):
    if journal is None:
        return False
    if journal["state"] in ("complete", "rolled_back"):
        _clear_terminal_init_journal(journal, dry_run)
        return False
    return _resume_interrupted_initialization(config, identifier, journal, dry_run)


def _prepare_initial(identifier, dry_run, interactive=False):
    paths = discover_configs()
    matching_configs = [path for path in paths if path.stem == identifier]
    if not matching_configs:
        raise SynoPhotosError(
            f"Album configuration not found: {identifier}", ExitCode.ERROR_ALBUM
        )
    if len(matching_configs) > 1:
        raise SynoPhotosError(
            f"Ambiguous album configuration: {identifier}", ExitCode.ERROR_ALBUM
        )

    config = load_config(matching_configs[0])
    journal = load_sync_journal()
    if interactive and journal is not None:
        raise SynoPhotosError(
            "Finish pending recovery before initialization.", ExitCode.ERROR_JOURNAL
        )
    if _handle_existing_init_journal(config, identifier, journal, dry_run):
        return None

    validate_new_album(
        config,
        (path for path in paths if path != matching_configs[0]),
    )
    manifest_path = get_manifest_path(config)
    backup_path = manifest_path.with_name(manifest_path.name + MANIFEST_BACKUP_SUFFIX)

    if manifest_path.exists() or manifest_path.is_symlink():
        raise SynoPhotosError(
            f"Manifest already exists: {manifest_path}", ExitCode.ERROR_MANIFEST
        )

    if backup_path.exists() or backup_path.is_symlink():
        raise SynoPhotosError(
            "Manifest backup already exists without current manifest: "
            f"{backup_path}. Manual review required.",
            ExitCode.ERROR_MANIFEST,
        )

    logging.info(
        "Initializing album: %s",
        config["name"],
    )

    source_inventories, photos_inventory = inventory_initial_state(config)

    plan, manifest = build_initial_plan(
        config,
        source_inventories,
        photos_inventory,
    )

    return (
        config,
        plan,
        manifest,
        {
            "sources": source_inventories,
            "photos": photos_inventory,
        },
    )


def _execute_initial(prepared, dry_run):
    config, plan, manifest, inventories = prepared
    total = len(manifest["files"])
    photos = len(plan["copy_to_photos"])
    uploads = len(plan["copy_to_uploads"])
    logging.info("Initial inventory: %d files.", total)
    logging.info("Files to copy to Photos: %d", photos)
    logging.info("Files to copy to Uploads: %d", uploads)
    logging.info("Files already identical: %d", total - photos - uploads)
    execute_initial_plan(
        config, plan, manifest, dry_run=dry_run, inventory_state=inventories
    )


@failure_code(ExitCode.ERROR_TRANSACTION)
def initialize_album(identifier, dry_run=False):
    """Initialize an album or resume its interrupted transaction."""
    prepared = _prepare_initial(identifier, dry_run)
    if prepared is not None:
        _execute_initial(prepared, dry_run)


@failure_code(ExitCode.ERROR_TRANSACTION)
def review_initialization(identifier, approved=None):
    """Under the caller's lock, preview changes or apply an approved snapshot."""
    prepared = _prepare_initial(identifier, dry_run=True, interactive=True)
    config, plan, _, inventories = prepared
    # Manifest generation timestamps change even when all inputs are identical.
    snapshot = (config, plan, inventories)
    if approved == snapshot:
        _execute_initial(prepared, dry_run=False)
        return None
    if approved is not None:
        logging.info("Initialization plan changed. Review the new preview.")
    logging.info("Photos folder: %s", config["target"])
    for source in config["sources"]:
        logging.info("Source folder: %s", source["source"])
    logging.info("Upload folder: %s", config["sources"][0]["upload"])
    _execute_initial(prepared, dry_run=True)
    return snapshot
