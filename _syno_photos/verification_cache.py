"""Disposable per-album verification records. Call under the process lock."""

import hashlib
import json
import logging
import os
import secrets
import stat
from contextlib import contextmanager

from . import settings
from .common import SynoPhotosError, failure_code
from .exit_codes import ExitCode, warn
from .filesystem import open_directory_nofollow, safe_component

VERSION = 1
ROOT = (0, 0)
METADATA = ("device", "inode", "size", "mtime_ns", "ctime_ns")


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _summary(files):
    rows = {name: [entry[key] for key in METADATA] for name, entry in files.items()}
    return {"files": len(rows), "metadata_sha256": _digest(rows)}


def snapshot(config, manifest, sources, photos):
    """Fingerprint the validated configuration and each side independently."""
    return {
        "configuration_sha256": _digest(config),
        "manifest_sha256": _digest(manifest),
        "sources": {key: _summary(files) for key, files in sources.items()},
        "photos": _summary(photos),
    }


def _filename(album_id):
    return safe_component(album_id, "Cache album ID") + ".json"


def _unsafe():
    raise SynoPhotosError("Unsafe verification cache storage.", ExitCode.ERROR_CACHE)


def _check(info, directory=False):
    if (info.st_uid, info.st_gid) != ROOT:
        _unsafe()
    if directory:
        if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
            _unsafe()
    elif (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
    ):
        _unsafe()


@contextmanager
def _directory(create=False):
    """Never create storage on lookup or invalidation."""
    parent = open_directory_nofollow(settings.current.run_dir)
    try:
        info = os.fstat(parent)
        if info.st_uid != ROOT[0] or stat.S_IMODE(info.st_mode) != 0o700:
            _unsafe()
        name = settings.current.cache_dir.name
        try:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            if not create:
                yield None
                return
            os.mkdir(name, 0o700, dir_fd=parent)
            os.fsync(parent)
        else:
            _check(info, directory=True)
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            _check(os.fstat(fd), directory=True)
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def _exists(directory, name):
    if directory is None:
        return False
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    _check(info)
    return True


def _read(directory, name):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as handle:
        _check(os.fstat(handle.fileno()))
        return json.load(handle, object_pairs_hook=settings.unique_keys)


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_summary(summary):
    return (
        isinstance(summary, dict)
        and set(summary) == {"files", "metadata_sha256"}
        and _integer(summary["files"])
        and summary["files"] >= 0
        and _valid_hash(summary["metadata_sha256"])
    )


def _valid_hash(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _validate(data, album_id):
    if not isinstance(data, dict) or set(data) != {
        "version",
        "album_id",
        "last_full_check_ns",
        "snapshot",
        "checksum",
    }:
        raise ValueError("invalid record")
    state = data["snapshot"]
    if (
        data["album_id"] != album_id
        or not _integer(data["last_full_check_ns"])
        or data["last_full_check_ns"] <= 0
    ):
        raise ValueError("invalid album or verification timestamp")
    if (
        not isinstance(state, dict)
        or set(state)
        != {"configuration_sha256", "manifest_sha256", "sources", "photos"}
        or not _valid_hash(state["configuration_sha256"])
        or not _valid_hash(state["manifest_sha256"])
        or not _valid_summary(state["photos"])
    ):
        raise ValueError("invalid verification snapshot")
    if (
        not isinstance(state["sources"], dict)
        or not {"primary", "upload"} <= state["sources"].keys()
        or not all(_valid_summary(item) for item in state["sources"].values())
    ):
        raise ValueError("invalid album or inventory")
    if data["checksum"] != _digest({k: v for k, v in data.items() if k != "checksum"}):
        raise ValueError("checksum mismatch")


def load(album_id):
    """Return a checked record or a cache miss. Unsafe objects are fatal."""
    name = _filename(album_id)
    try:
        with _directory() as directory:
            if not _exists(directory, name):
                logging.info("No verification cache for %s.", album_id)
                return None
            data = _read(directory, name)
        version = data.get("version") if isinstance(data, dict) else None
        if not _integer(version):
            raise ValueError("invalid version")
        if version != VERSION:
            logging.info("Unsupported verification cache version for %s.", album_id)
            return None
        _validate(data, album_id)
        return data
    except (OSError, ValueError, RecursionError) as exc:
        warn(
            ExitCode.WARN_CACHE, "Ignoring verification cache for %s: %s", album_id, exc
        )
        return None


def _publish(directory, name, data):
    temporary = ".tmp-" + secrets.token_hex(16)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _check(os.fstat(fd))
            json.dump(data, handle, sort_keys=True)
            handle.flush()
            os.fsync(fd)
        _exists(directory, name)
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        os.unlink(temporary, dir_fd=directory)
        raise
    os.fsync(directory)


def save(album_id, state, last_full_check_ns):
    """Publish a verified snapshot after success. An I/O failure is nonfatal."""
    name = _filename(album_id)
    data = {
        "version": VERSION,
        "album_id": album_id,
        "snapshot": state,
        "last_full_check_ns": last_full_check_ns,
    }
    data["checksum"] = _digest(data)
    _validate(data, album_id)
    try:
        with _directory(create=True) as directory:
            _publish(directory, name, data)
    except OSError as exc:
        warn(
            ExitCode.WARN_CACHE,
            "Cannot save verification cache for %s: %s",
            album_id,
            exc,
        )


@failure_code(ExitCode.ERROR_CACHE)
def invalidate(album_id):
    """Durably retire any cached state before modifying the album."""
    name = _filename(album_id)
    with _directory() as directory:
        if _exists(directory, name):
            os.unlink(name, dir_fd=directory)
            os.fsync(directory)


@failure_code(ExitCode.ERROR_CACHE)
def invalidate_if_present(album_id):
    """Also retire records retained across a switch back to full mode."""
    try:
        settings.current.cache_dir.lstat()
    except FileNotFoundError:
        return
    invalidate(album_id)
