"""Interactive album creation and optional initialization."""

import json
import logging
import os
import shlex
import stat
import sys
import tempfile
import unicodedata
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import config, settings
from . import filesystem as fs
from .common import VERSION, SynoPhotosError, failure_code
from .exit_codes import ExitCode
from .journal_store import warn_stale_journal_temps
from .locks import LockBusy, ProcessLock
from .scheduler_guard import SchedulerGuard
from .workflows import review_initialization


def _ask(label, default=""):
    try:
        return input(label).strip() or default
    except (KeyboardInterrupt, EOFError) as exc:
        raise SynoPhotosError(
            "Album creation cancelled.", ExitCode.ERROR_ARGUMENTS
        ) from exc


def _field(label, validate, default=""):
    prompt = f"{label} [{default}]: " if default else f"{label}: "
    while True:
        value = _ask(prompt, default)
        try:
            validate(value)
            return value
        except SynoPhotosError as exc:
            print(f"Invalid input: {exc}", file=sys.stderr)


def _suggest(name):
    mapping = str.maketrans(
        {
            "ä": "ae",
            "ö": "oe",
            "ü": "ue",
            "Ä": "Ae",
            "Ö": "Oe",
            "Ü": "Ue",
            "ß": "ss",
            "ẞ": "SS",
        }
    )
    text = unicodedata.normalize("NFC", name).translate(mapping)
    value = "".join(char for char in text if char.isalnum() or char in "-_")
    return value.encode("utf-8")[:246].decode("utf-8", errors="ignore")


def _available(path):
    manifest = settings.current.manifest_dir / path.name
    for item in (path, manifest, manifest.with_suffix(".json.bak")):
        if os.path.lexists(item):
            raise SynoPhotosError(f"Already exists: {item}")


def _identifier(value):
    fs.safe_component(value, "Album ID")
    if value.lower().endswith(".json") or len(os.fsencode(value)) > 246:
        raise SynoPhotosError("Enter an ID without .json, at most 246 bytes.")
    _available(settings.current.album_config_dir / (value + ".json"))


def _check_path(path):
    if ".syno_photos_quarantine" in path.parts or "@eaDir" in path.parts:
        raise SynoPhotosError(f"Reserved path: {path}")
    fs.validate_data_volume(path if path.exists() else path.parent)


def _separate(path, others):
    for other in others:
        if path == other or path in other.parents or other in path.parents:
            raise SynoPhotosError(f"Overlapping folders: {path} and {other}")


def _destination(root, relative):
    for part in relative.split("/"):
        fs.safe_component(part, "folder")
        if len(os.fsencode(part)) > 255:
            raise SynoPhotosError("Folder name exceeds 255 bytes.")
    path = root / relative
    fs.check_no_symlinks(path)
    if not path.parent.is_dir() or (path.exists() and not path.is_dir()):
        raise SynoPhotosError(f"Expected directory with existing parent: {path}")
    _check_path(path)
    return path


def _project(value):
    path = fs.checked_project(value, "project")
    _check_path(path)
    return path


def _source(project, destinations, seen):
    def validate(value):
        path = fs.checked_relative_directory(project, value, "source_folder")
        _check_path(path)
        _separate(path, destinations)
        if path in seen:
            raise SynoPhotosError(f"Duplicate source directory: {path}")
        seen.add(path)

    return _field(
        "Secondary source folder" if seen else "Primary source folder", validate
    )


def _upload(project, value, others):
    path = _destination(project, fs.safe_component(value, "upload_folder"))
    _separate(path, others)
    return path


def _sources(target):
    seen = set()
    project = _field("Primary project relative to project_root", _project)
    root = _project(project)
    source = _source(root, [target], seen)
    upload = _field(
        "Upload folder", lambda v: _upload(root, v, [target, *seen]), "Uploads"
    )
    primary = {"project": project, "source_folder": source, "upload_folder": upload}
    secondary = []
    while True:
        project = _field(
            "Secondary project relative to project_root (Enter to finish)",
            lambda v: v and _project(v),
        )
        if not project:
            return primary, secondary
        source = _source(_project(project), [target, root / upload], seen)
        secondary.append({"project": project, "source_folder": source})


def _collect():
    names, targets = config.album_identities(config.discover_configs(warn_empty=False))

    def validate(value):
        path = _destination(settings.current.photos_root, value)
        if path in targets:
            raise SynoPhotosError(f"Duplicate Photos target: {path}")
        if path.name in names:
            raise SynoPhotosError(f"Duplicate album name: {path.name}")

    target = _field("Photos folder relative to photos_root", validate)
    name = Path(target).name
    identifier = _field("Album ID", _identifier, _suggest(name))
    primary, secondary = _sources(settings.current.photos_root / target)
    return identifier, {
        "version": VERSION,
        "name": name,
        "primary": primary,
        "secondary": secondary,
        "photos_target": target,
    }


@contextmanager
def _exclusive(preview):
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(ProcessLock(dry_run=preview))
                break
            except LockBusy:
                _ask(
                    "Another syno_photos process holds the lock. "
                    "Press Enter to retry or Ctrl+C to cancel. "
                )
        yield


def _candidate(data):
    name = config.validate_album_metadata(data)
    primary = config.validate_source(data["primary"], "primary")
    sources = [primary] + config.validate_secondary_sources(data, primary)
    target = _destination(settings.current.photos_root, data["photos_target"])
    paths = [item["source"] for item in sources]
    for path in paths:
        _check_path(path)
    _separate(target, paths)
    upload = _upload(
        primary["project"], data["primary"]["upload_folder"], [target, *paths]
    )
    primary["upload"] = upload
    return {"name": name, "target": target, "sources": sources}


def _plan(path, data):
    paths = settings.current
    if os.path.lexists(paths.journal_file):
        raise SynoPhotosError(
            "Finish pending recovery before create.", ExitCode.ERROR_JOURNAL
        )
    fs.check_no_symlinks(path.parent)
    info = path.parent.stat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise SynoPhotosError(f"Expected private album directory (0700): {path.parent}")
    _available(path)
    candidate = _candidate(data)
    config.validate_new_album(candidate, config.discover_configs(warn_empty=False))
    folders = (candidate["target"], candidate["sources"][0]["upload"])
    return {folder: folder.exists() for folder in folders}


@failure_code(ExitCode.ERROR_DIRECTORY)
def _mkdir(folder):
    parent = fs.open_directory_nofollow(folder.parent)
    try:
        os.mkdir(folder.name, mode=0o777, dir_fd=parent)
        fs.enforce_inherited_synology_acl(
            Path("/proc/self/fd") / str(parent) / folder.name, parent_fd=parent
        )
        os.fsync(parent)
    finally:
        os.close(parent)


def _publish(path, content):
    # Publish complete JSON without replacing a concurrently created file.
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8"
    ) as temp:
        os.fchmod(temp.fileno(), 0o600)
        temp.write(content + "\n")
        temp.flush()
        os.fsync(temp.fileno())
        config.load_config(Path(temp.name))
        os.link(temp.name, path)
    fd = fs.open_directory_nofollow(path.parent)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@failure_code(ExitCode.ERROR_CONFIG)
def create_album(dry_run, config_file=None):
    """Keep the CLI unlocked during user input and verify the plan again on apply."""
    identifier, data = _collect()
    path = settings.current.album_config_dir / (identifier + ".json")
    content = json.dumps(data, ensure_ascii=False, indent=2)
    guard = SchedulerGuard()
    with _exclusive(True):
        warn_stale_journal_temps()
        plan = _plan(path, data)
        prompt = None if dry_run else guard.creation_prompt()
    for folder, exists in plan.items():
        logging.info("%s directory: %s", "Reuse" if exists else "Create", folder)
    logging.info("New configuration %s\n%s", path, content)
    if prompt is None:
        return
    if _ask(prompt).lower() not in ("y", "yes"):
        logging.info("Cancelled. No album changes made.")
        return
    try:
        with guard.locked(lambda: _exclusive(False)) as proceed:
            if not proceed:
                return
            _save_album(path, data, plan, content, guard)
            logging.info("Album configuration saved: %s", path)
            preview = review_initialization(identifier)
        _confirm_initialization(identifier, preview, config_file, guard)
    finally:
        guard.report()


def _save_album(path, data, plan, content, guard):
    try:
        if plan != _plan(path, data):
            raise SynoPhotosError("Folders changed. Review the plan again.")
        for folder, exists in plan.items():
            if not exists:
                _mkdir(folder)
        _publish(path, content)
    except (OSError, SynoPhotosError, KeyboardInterrupt):
        if not os.path.lexists(path) and not os.path.lexists(
            settings.current.journal_file
        ):
            guard.restore()
        raise


def _confirm_initialization(identifier, preview, config_file, guard):
    while preview is not None:
        logging.info("Review folder permissions in Synology Photos before proceeding.")
        try:
            if _ask("Initialize this album now? [Y/n] ", "yes").lower() not in (
                "y",
                "yes",
            ):
                command = [sys.executable, sys.argv[0]]
                if config_file:
                    command.extend(["--config", config_file])
                command.extend(["init", "--album", identifier])
                logging.info(
                    "Initialization deferred. Configuration saved. "
                    "Keep scheduled sync paused until initialization completes.\n"
                    "%s --dry-run\n%s",
                    shlex.join(command),
                    shlex.join(command),
                )
                return
            with guard.locked(lambda: _exclusive(False)) as proceed:
                if not proceed:
                    return
                preview = review_initialization(identifier, approved=preview)
                if preview is None:
                    guard.finish(identifier)
        except SynoPhotosError as exc:
            if exc.code == ExitCode.ERROR_ARGUMENTS:
                raise SynoPhotosError(
                    f"Initialization cancelled. Configuration saved for {identifier}. "
                    "Keep scheduled sync paused until initialization completes.",
                    exc.code,
                ) from exc
            raise
