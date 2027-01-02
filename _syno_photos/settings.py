"""Load installation paths once per CLI invocation, before opening the log."""

import json
import os
import re
import stat
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Optional

from .common import SynoPhotosError
from .exit_codes import ExitCode


def default_config(module_path):
    """Locate custom/etc next to the installed custom/scripts tree."""
    module = Path(module_path).resolve()
    if module.parts[-4:-1] == ("scripts", "sbin", "_syno_photos"):
        return module.parents[3] / "etc" / "syno_photos.json"
    return None


DEFAULT_CONFIG = default_config(__file__)
VOLUME_PATHS = ("project_root", "photos_root", "run_dir")


@dataclass(frozen=True)
class Verification:
    """Verification policy for an installation."""

    mode: str = "full"
    full_check_interval_hours: int = 24


@dataclass(frozen=True)
class Paths:  # pylint: disable=too-many-instance-attributes
    """Installation paths and optional task settings from the same JSON file."""

    volume_root: Path
    project_root: Path
    photos_root: Path
    album_config_dir: Path
    manifest_dir: Path
    run_dir: Path
    log_file: Path
    scheduler_task: Optional[str] = None
    verification: Verification = Verification()

    @property
    def cache_dir(self):
        """Keep disposable verification hints outside manifest storage."""
        return self.run_dir / "syno_photos_cache"

    @property
    def lock_file(self):
        """Keep the lock and the transaction journal together."""
        return self.run_dir / "syno_photos.flock"

    @property
    def journal_file(self):
        """Return the canonical transaction journal."""
        return self.run_dir / "syno_photos.journal.json"


# The CLI sets this per invocation after validating the settings file.
current: Optional[Paths] = None  # pylint: disable=invalid-name


def unique_keys(pairs):
    """Reject duplicate keys in settings and verification records."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result


def _scheduler_options(data):
    task = data.pop("scheduler_task", None)
    if task is not None and (
        not isinstance(task, str)
        or not task
        or task != task.strip()
        or not task.isprintable()
    ):
        raise ValueError("scheduler_task must be a nonempty task name or null")
    return {"scheduler_task": task}


def _verification_options(data):
    if "verification" not in data:
        return Verification()
    options = data.pop("verification")
    if not isinstance(options, dict) or set(options) - {
        "mode",
        "full_check_interval_hours",
    }:
        raise ValueError("invalid verification settings")
    mode = options.get("mode")
    if mode not in ("full", "adaptive"):
        raise ValueError("verification.mode must be full or adaptive")
    hours = options.get("full_check_interval_hours", 24)
    if isinstance(hours, bool) or not isinstance(hours, int) or hours <= 0:
        raise ValueError(
            "verification.full_check_interval_hours must be a positive integer"
        )
    return Verification(mode, hours)


def parse_volume(volume):
    """Validate a DSM volume name before resolving relative settings."""
    if not isinstance(volume, str) or not re.fullmatch(r"/volume[1-9][0-9]*", volume):
        raise ValueError("volume_root must be /volume followed by a positive integer")
    return Path(volume)


def parse_paths(data):
    """Validate settings from a file or interactive setup."""

    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    data = data.copy()
    options = _scheduler_options(data)
    options["verification"] = _verification_options(data)
    keys = {field.name for field in fields(Paths)} - options.keys()
    if keys != data.keys():
        raise ValueError(f"missing or unknown keys: {sorted(keys ^ data.keys())}")
    volume = parse_volume(data["volume_root"])
    values = {}
    for key, value in data.items():
        if not isinstance(value, str) or any(c in value for c in "\0\r\n"):
            raise ValueError(f"invalid path for {key}")
        path = Path(value)
        if ".." in path.parts or not path.name:
            raise ValueError(f"{key} must name a path without '..'")
        if key in VOLUME_PATHS:
            if path.is_absolute():
                raise ValueError(f"{key} must be relative to volume_root")
            path = Path(volume) / path
        elif path.anchor != "/":
            raise ValueError(f"{key} must be absolute")
        values[key] = path
    paths = Paths(**values, **options)
    for path in values.values():
        if paths.cache_dir == path or paths.cache_dir in path.parents:
            raise ValueError("configured path conflicts with verification cache")
    return paths


def load(filename=None):
    """Require a settings file even for an initial dry run."""
    path = DEFAULT_CONFIG if filename is None else Path(filename)
    if path is None:
        raise SynoPhotosError(
            "Cannot locate syno_photos.json outside scripts/sbin. Specify --config.",
            ExitCode.ERROR_CONFIG,
        )
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise ValueError("expected a root-owned regular file with mode 0600")
            paths = parse_paths(json.load(handle, object_pairs_hook=unique_keys))
            if (
                paths.cache_dir in path.absolute().parents
                or path.absolute() == paths.cache_dir
            ):
                raise ValueError("keep settings outside the verification cache")
            if path.absolute().parent == paths.album_config_dir:
                raise ValueError(
                    "keep settings outside the album configuration directory"
                )
            if paths.log_file in (path.absolute(), paths.lock_file, paths.journal_file):
                raise ValueError("log_file conflicts with a settings or runtime file")
            return paths
    except (OSError, ValueError) as exc:
        raise SynoPhotosError(
            f"Cannot load settings {path}: {exc}", ExitCode.ERROR_CONFIG
        ) from exc


def administrative_directories(paths):
    """Directories provisioned by setup and required by all runtime modes."""
    return (
        paths.album_config_dir,
        paths.manifest_dir,
        paths.run_dir,
        paths.log_file.parent,
    )


def validate_directories(paths):
    """Report missing setup directories before logging or locking."""
    for directory in administrative_directories(paths):
        try:
            directory.lstat()
        except FileNotFoundError as exc:
            raise SynoPhotosError(
                f"Missing administrative directory: {directory}. "
                "Run setup_syno_photos.py with the same configuration.",
                ExitCode.ERROR_DIRECTORY,
            ) from exc
        if directory.is_symlink() or not directory.is_dir():
            raise SynoPhotosError(
                f"Expected an existing administrative directory: {directory}",
                ExitCode.ERROR_DIRECTORY,
            )
