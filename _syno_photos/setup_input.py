"""Collect first-install settings without writing or modifying DSM tasks."""

import json
import os
import sys
import tempfile
from pathlib import Path

from . import local_quarantine, scheduler, settings
from .common import SynoPhotosError, failure_code
from .exit_codes import ExitCode
from .filesystem import check_no_symlinks, open_directory_nofollow, validate_data_volume
from .interactive import ask_name


def _field(label, default, validate):
    prompt = f"{label} [{default}]: " if default else f"{label} (Enter to skip): "
    while True:
        value = ask_name(prompt, str(default))
        try:
            return validate(value)
        except (ValueError, SynoPhotosError, OSError) as exc:
            print(f"Invalid input: {exc}", file=sys.stderr)


def _path(value, root=None):
    path = Path(value)
    if (
        not path.name
        or ".." in path.parts
        or not value.isprintable()
        or local_quarantine.NAME in path.parts
    ):
        raise ValueError("Expected a valid path outside quarantine.")
    if root is None:
        if path.anchor != "/":
            raise ValueError("Enter an absolute path.")
    else:
        if path.is_absolute():
            raise ValueError(f"Enter a path relative to {root}.")
        path = root / path
    check_no_symlinks(path)
    return path


def _volume(value):
    volume = settings.parse_volume(value)
    validate_data_volume(volume=volume)
    return volume


def _base(value):
    base = _path(value)
    if base.exists() and not base.is_dir():
        raise ValueError("Expected a directory.")
    return base


def _share(volume, value):
    path = _path(value, volume)
    validate_data_volume(path, volume=volume)
    local_quarantine.provision(path)
    return path


def _verification():
    def mode(value):
        if value.lower() not in ("adaptive", "full"):
            raise ValueError("Choose adaptive or full.")
        return value.lower()

    def hours(value):
        if not value.isascii() or not value.isdecimal() or int(value) < 1:
            raise ValueError("Enter a positive whole number of hours.")
        return int(value)

    print(
        "Adaptive sync reuses hashes for unchanged metadata. Changes invisible "
        "to metadata checks can go undetected until the next full scan. "
        "Full mode reads every file on every sync."
    )
    choice = _field("Verification mode (adaptive/full)", "adaptive", mode)
    options = {"mode": choice}
    if choice == "adaptive":
        options["full_check_interval_hours"] = _field(
            "Full check interval in hours",
            settings.Verification().full_check_interval_hours,
            hours,
        )
    return options


def _task(value):
    if not value:
        return None
    if not value.isprintable():
        raise ValueError("Invalid task name.")
    scheduler.get_task(value)
    return value


@failure_code(ExitCode.ERROR_CONFIG)
def new_file(value):
    """Refuse existing settings, including dangling links."""
    path = _path(value)
    if os.path.lexists(path):
        raise ValueError(
            f"Settings already exist: {path}. Run setup without --interactive."
        )
    return path


def collect(filename, inspect):
    """Return a destination and JSON-compatible settings with derived defaults."""
    if filename is not None:
        new_file(filename)
    volume = _field("Data volume", "/volume1", _volume)
    base = _field("Administrative base directory", volume / "custom", _base)

    def share(value):
        return _share(volume, value)

    project = _field(f"SMB project root relative to {volume}", "Projects", share)
    photos = _field(f"Photos root relative to {volume}", "photo", share)

    def separate(path):
        if any(
            path == r or r in path.parents or path in r.parents
            for r in (project, photos)
        ):
            raise ValueError("Keep administrative paths separate from media roots.")
        return path

    def destination(value):
        path = separate(new_file(value))
        inspect(path.parent, {}, log_only=False)
        return path

    output = (
        destination(filename)
        if filename is not None
        else _field("Configuration file", base / "etc/syno_photos.json", destination)
    )
    private = []

    def admin_path(value, root=None):
        path = separate(_path(value, root))
        if any(
            path == d or path in d.parents or d in path.parents
            for d in [output, *private]
        ):
            raise ValueError("Choose a separate administrative path.")
        return path

    def directory(value, root=None):
        path = admin_path(value, root)
        existing = inspect(path, {}, log_only=False)
        if root:
            validate_data_volume(existing, volume=volume)
        private.append(path)
        return path

    def log(value):
        path = admin_path(value)
        if path.exists() and not path.is_file():
            raise ValueError("Choose a log file outside private data directories.")
        inspect(path.parent, {}, log_only=True)
        return path

    runtime = base / "run" if volume in base.parents else volume / "custom/run"
    return output, {
        "volume_root": str(volume),
        "project_root": str(project.relative_to(volume)),
        "photos_root": str(photos.relative_to(volume)),
        "album_config_dir": str(
            _field(
                "Album configuration directory",
                base / "etc/syno_photos_albums",
                directory,
            )
        ),
        "manifest_dir": str(
            _field("Manifest directory", base / "etc/syno_photos_manifests", directory)
        ),
        "run_dir": str(
            _field(
                f"Runtime directory relative to {volume}",
                runtime.relative_to(volume),
                lambda v: directory(v, volume),
            ).relative_to(volume)
        ),
        "log_file": str(_field("Log file", base / "log/synology-photos.log", log)),
        "scheduler_task": _field("Existing DSM task name", "", _task),
        "verification": _verification(),
    }


def publish(path, data):
    """Publish a complete private file atomically without replacing another file."""
    parent = open_directory_nofollow(path.parent)
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, mode="w", encoding="utf-8"
        ) as temp:
            os.fchmod(temp.fileno(), 0o600)
            json.dump(data, temp, ensure_ascii=False, indent=2)
            temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
            if settings.load(temp.name) != settings.parse_paths(data):
                raise SynoPhotosError("Unexpected settings content.")
            os.link(temp.name, path.name, dst_dir_fd=parent)
        os.fsync(parent)
    finally:
        os.close(parent)
