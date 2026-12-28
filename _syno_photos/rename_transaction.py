"""One durable undo record for a same-parent folder and its private metadata."""

import json
import logging
import os
import stat
import tempfile
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import config, manifests, settings
from . import filesystem as fs
from .common import (
    MANIFEST_BACKUP_SUFFIX,
    SYNC_JOURNAL_VERSION,
    SynoPhotosError,
    failure_code,
)
from .exit_codes import ExitCode
from .journal_store import load_sync_journal, write_sync_journal


def _read(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise SynoPhotosError(f"Expected a private regular file: {path}")
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeError as exc:
        raise SynoPhotosError(f"Invalid UTF-8 metadata: {path}") from exc


def _persist(path, content):
    parent = fs.open_directory_nofollow(path.parent)
    try:
        if content is None:
            path.unlink()
        else:
            fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".rename-")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content.encode("utf-8"))
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp, path)
            finally:
                Path(temp).unlink(missing_ok=True)
        os.fsync(parent)
    finally:
        os.close(parent)


def _identity(info):
    return [info.st_dev, info.st_ino]


def _folder(parent, leaf):
    try:
        info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise SynoPhotosError(f"Unsafe folder entry: {leaf}")
    return _identity(info)


def _valid_leaf(name):
    fs.safe_component(name, "Photos folder")
    if (
        name.casefold() in ("@eadir", ".syno_photos_quarantine", "#recycle")
        or len(os.fsencode(name)) > 255
        or not name.isprintable()
    ):
        raise SynoPhotosError(f"Invalid or reserved folder name: {name!r}")


def _json(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


@dataclass(frozen=True)
class RenamePlan:  # pylint: disable=too-many-instance-attributes
    """Retain exact original JSON bytes, including any previous backup."""

    identifier: str
    name: str
    original: str
    manifest: str
    backup: Optional[str]
    parent_id: list
    folder_id: list
    roots: list
    timestamp: str

    @property
    def old(self):
        """Derive the original target only from validated relative components."""
        relative = json.loads(self.original)["photos_target"]
        for part in relative.split("/"):
            _valid_leaf(part)
        return settings.current.photos_root / relative

    @property
    def new(self):
        """Keep the original parent."""
        _valid_leaf(self.name)
        return self.old.with_name(self.name)

    def changes(self):
        """Build deterministic old/new pairs for replay and drift detection."""
        paths = settings.current
        fs.safe_component(self.identifier, "Album ID")
        album = paths.album_config_dir / (self.identifier + ".json")
        manifest = manifests.get_manifest_path({"config_path": album})
        backup = Path(str(manifest) + MANIFEST_BACKUP_SUFFIX)
        data = json.loads(self.original)
        data.update(
            name=self.name, photos_target=str(self.new.relative_to(paths.photos_root))
        )
        updated = dict(
            json.loads(self.manifest), album=self.name, updated_at=self.timestamp
        )
        return [
            (album, self.original, _json(data)),
            (backup, self.backup, self.manifest),
            (manifest, self.manifest, _json(updated)),
        ]

    def position(self, move_to=None):
        """Require one exact directory identity and no competing destination."""
        parent = fs.open_directory_nofollow(self.old.parent)
        try:
            if _identity(os.fstat(parent)) != self.parent_id:
                raise SynoPhotosError("Album parent changed.")
            pair = (_folder(parent, self.old.name), _folder(parent, self.name))
            if pair == (self.folder_id, None):
                current = self.old
            elif pair == (None, self.folder_id):
                current = self.new
            else:
                raise SynoPhotosError("Ambiguous, missing or replaced album directory.")
            if move_to is not None and current != move_to:
                fs.rename_noreplace_at(parent, current.name, parent, move_to.name)
                os.fsync(parent)
                if (
                    _folder(parent, move_to.name) != self.folder_id
                    or _folder(parent, current.name) is not None
                ):
                    raise SynoPhotosError("Directory identity changed during rename.")
            return current
        finally:
            os.close(parent)

    def verify(self, final=None):
        """For recovery accept only known intermediate metadata and locations."""
        if self.roots != _roots():
            raise SynoPhotosError("Installation paths changed.")
        current = self.position()
        if final is not None and current != (self.new if final else self.old):
            raise SynoPhotosError("Unexpected album location.")
        for path, before, after in self.changes():
            allowed = (
                (before, after) if final is None else (after if final else before,)
            )
            if _read(path) not in allowed:
                raise SynoPhotosError(f"Unexpected metadata: {path}")

    def apply(self, forward):
        """Move once, install private files atomically and verify the layout."""
        self.verify(False if forward else None)
        self.position(self.new if forward else self.old)
        for path, before, after in self.changes():
            desired = after if forward else before
            current = _read(path)
            if current not in (before, after):
                raise SynoPhotosError(f"Metadata changed: {path}")
            if current != desired:
                _persist(path, desired)
        config.validate_all_configs()
        self.verify(forward)


def _roots():
    paths = settings.current
    for folder in (paths.album_config_dir, paths.manifest_dir):
        fs.check_no_symlinks(folder)
        info = folder.lstat()
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise SynoPhotosError(f"Expected a private directory: {folder}")
    return [
        str(paths.photos_root),
        str(paths.album_config_dir),
        str(paths.manifest_dir),
    ]


@failure_code(ExitCode.ERROR_CONFIG)
def prepare(album, name, timestamp=None):
    """Validate all initialized albums and capture the proposed change."""
    if load_sync_journal(allow_rename=True):
        raise SynoPhotosError("Finish pending recovery first.", ExitCode.ERROR_JOURNAL)
    roots = _roots()
    path = album["config_path"]
    configs = config.validate_all_configs()
    if album not in configs:
        raise SynoPhotosError("Album changed. Review again.")
    old = album["target"]
    _valid_leaf(name)
    if name == old.name or os.path.lexists(old.with_name(name)):
        raise SynoPhotosError("Photos destination already exists.")
    candidate = dict(album, name=name, target=old.with_name(name))
    config.validate_new_album(
        candidate, (c["config_path"] for c in configs if c != album)
    )
    manifest = manifests.get_manifest_path(album)
    plan = RenamePlan(
        path.stem,
        name,
        _read(path),
        _read(manifest),
        _read(Path(str(manifest) + MANIFEST_BACKUP_SUFFIX)),
        _identity(old.parent.lstat()),
        _identity(old.lstat()),
        roots,
        timestamp or datetime.now().astimezone().isoformat(),
    )
    plan.verify(False)
    manifests.validate_manifest_candidate(candidate, json.loads(plan.changes()[-1][2]))
    return plan


@failure_code(ExitCode.ERROR_RECOVERY)
def pending(identifier):
    """Recover only a protected rename record for this installation."""
    journal = load_sync_journal(allow_rename=True)
    if not journal or journal.get("workflow") != "rename":
        raise SynoPhotosError("No interrupted rename to recover.")
    try:
        plan = RenamePlan(**journal["rename"])
        if identifier is not None and plan.identifier != identifier:
            raise SynoPhotosError("Pending rename belongs to another album.")
        plan.verify()
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise SynoPhotosError("Invalid rename journal.") from exc
    return plan


def _finish(plan):
    if pending(plan.identifier) != plan:
        raise SynoPhotosError("Rename journal changed.", ExitCode.ERROR_JOURNAL)
    _persist(settings.current.journal_file, None)


@failure_code(ExitCode.ERROR_ROLLBACK)
def rollback(plan):
    """Restore the pre-rename state even after a partially completed rollback."""
    if pending(plan.identifier) != plan:
        raise SynoPhotosError("Rename journal changed.")
    plan.apply(False)
    _finish(plan)
    logging.info("Restored album %s. Review Photos shares.", plan.identifier)


@failure_code(ExitCode.ERROR_TRANSACTION)
def execute(plan):
    """Journal removal is the commit point. Until then recovery restores originals."""
    if os.path.lexists(settings.current.journal_file):
        raise SynoPhotosError(
            "A transaction is already pending.", ExitCode.ERROR_JOURNAL
        )
    write_sync_journal(
        {
            "format_version": SYNC_JOURNAL_VERSION,
            "transaction_id": uuid.uuid4().hex,
            "workflow": "rename",
            "state": "prepared",
            "albums": [],
            "operations": [],
            "rename": asdict(plan),
        }
    )
    try:
        plan.apply(True)
    except (OSError, SynoPhotosError, KeyboardInterrupt):
        rollback(plan)
        raise
    _finish(plan)
    logging.info("Renamed album %s to %s.", plan.identifier, plan.name)
