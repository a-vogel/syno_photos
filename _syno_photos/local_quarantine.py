"""Private, descriptor-relative staging on the destination mount."""

import os
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import settings
from .common import SynoPhotosError, failure_code
from .exit_codes import ExitCode
from .filesystem import (
    check_boundary,
    check_linux_mode,
    open_directory_nofollow,
    safe_component,
    verify_open_file_metadata,
)

NAME = ".syno_photos_quarantine"
FLAGS = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


def _protect(fd, parent=False):
    info = os.fstat(fd)
    mode = stat.S_IMODE(info.st_mode)
    # Only the share root may use DSM ACLs. Private directories require mode 0700.
    unsafe = mode & 0o022 if parent else mode != 0o700 or info.st_gid != 0
    if info.st_uid != 0 or unsafe:
        raise SynoPhotosError(
            f"Unsafe quarantine directory: {os.readlink(f'/proc/self/fd/{fd}')}"
        )
    if not parent:
        check_linux_mode(fd)


def _root(operation):
    base = (
        settings.current.project_root
        if operation["action"] == "copy_to_uploads"
        else settings.current.photos_root
    )
    target = Path(operation["destination_root"])
    relative = Path(operation["relative_path"])
    if (
        base not in target.parents
        or relative.is_absolute()
        or not relative.parts
        or ".." in target.parts + relative.parts
        or NAME in target.parts + relative.parts
    ):
        raise SynoPhotosError("Invalid quarantine destination.")
    return base


def _open(stack, parent, name):
    child = os.open(name, FLAGS, dir_fd=parent)
    stack.callback(os.close, child)
    check_boundary(parent, child)
    _protect(child)
    return child


@failure_code(ExitCode.ERROR_QUARANTINE)
def provision(base, *, create=False):
    """Inspect or create the permanent quarantine root only during explicit setup."""
    with ExitStack() as stack:
        root = open_directory_nofollow(base)
        stack.callback(os.close, root)
        _protect(root, parent=True)
        if not create:
            try:
                os.stat(NAME, dir_fd=root, follow_symlinks=False)
            except FileNotFoundError:
                return False
        else:
            os.mkdir(NAME, 0o700, dir_fd=root)
            child = os.open(NAME, FLAGS, dir_fd=root)
            stack.callback(os.close, child)
            check_boundary(root, child)
            info = os.fstat(child)
            if info.st_uid != 0 or info.st_gid != 0 or os.listdir(child):
                raise SynoPhotosError(f"Unexpected new quarantine: {base / NAME}")
            os.fchmod(child, 0o700)
            os.fsync(child)
            os.fsync(root)
        verified = _open(stack, root, NAME)
        if create and not os.path.samestat(info, os.fstat(verified)):
            raise SynoPhotosError(f"Quarantine changed during setup: {base / NAME}")
        if os.listdir(verified):
            raise SynoPhotosError(f"Quarantine is not empty: {base / NAME}")
        return True


@contextmanager
def _base(base):
    with ExitStack() as stack:
        root = open_directory_nofollow(base)
        stack.callback(os.close, root)
        _protect(root, parent=True)
        try:
            fd = _open(stack, root, NAME)
        except FileNotFoundError as exc:
            raise SynoPhotosError(
                f"Missing required quarantine: {base / NAME}. "
                "Run setup_syno_photos.py with the same configuration."
            ) from exc
        yield fd


def _identity(fd):
    info = os.fstat(fd)
    return [info.st_dev, info.st_ino]


@failure_code(ExitCode.ERROR_QUARANTINE)
def preflight(operations):
    """Check all destination ancestors before changing any album."""
    checked = set()
    roots = set()
    for operation in operations:
        base = _root(operation)
        parent = (
            Path(operation["destination_root"])
            / Path(operation["relative_path"]).parent
        )
        if (base, parent) in checked:
            continue
        if base not in roots:
            roots.add(base)
            with _base(base) as fd:
                if os.listdir(fd):
                    raise SynoPhotosError(f"Unresolved quarantine under {base}.")
        checked.add((base, parent))
        with ExitStack() as stack:
            root = open_directory_nofollow(base)
            stack.callback(os.close, root)
            current = root
            for part in parent.relative_to(base).parts:
                try:
                    current = os.open(part, FLAGS, dir_fd=current)
                except FileNotFoundError:
                    break
                stack.callback(os.close, current)
                check_boundary(root, current)


@failure_code(ExitCode.ERROR_QUARANTINE)
def prepare(journal):
    """Bind each operation to a private per-transaction directory."""
    txid = safe_component(journal["transaction_id"], "transaction ID")
    bindings = {}
    for operation in journal["operations"]:
        base = _root(operation)
        if base not in bindings:
            with _base(base) as fd, ExitStack() as stack:
                if os.listdir(fd):
                    raise SynoPhotosError("Unexpected quarantine entries.")
                os.mkdir(txid, 0o700, dir_fd=fd)
                os.fsync(fd)
                child = _open(stack, fd, txid)
                if os.listdir(child):
                    raise SynoPhotosError("Quarantine must start empty.")
                bindings[base] = {"root": str(base), "identity": _identity(child)}
        operation["quarantine"] = bindings[base]


@contextmanager
def directory(journal, operation, parent_fd=None):
    """Reopen only a configured root and the journal-bound private directory."""
    base = _root(operation)
    binding = operation.get("quarantine", {})
    if binding.get("root") != str(base):
        raise SynoPhotosError("Quarantine root changed.")
    txid = safe_component(journal["transaction_id"], "transaction ID")
    with _base(base) as fd, ExitStack() as stack:
        child = _open(stack, fd, txid)
        if binding.get("identity") != _identity(child):
            raise SynoPhotosError("Quarantine directory changed.")
        if parent_fd is not None:
            check_boundary(child, parent_fd)
        yield child


def verify(fd, name, expected):
    """Check the original inode and contents before restoring or deleting."""
    safe_component(name, "quarantine file")
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        info = os.fstat(handle)
        if [expected.get("device"), expected.get("inode")] != _identity(
            handle
        ) or info.st_nlink != 1:
            raise SynoPhotosError("Unexpected quarantine identity or link count.")
        verify_open_file_metadata(handle, expected, name)
    finally:
        os.close(handle)


def cleanup_directories(journal):
    """Remove only empty transaction directories, including interrupted staging."""
    txid = safe_component(journal["transaction_id"], "transaction ID")
    seen = set()
    for operation in journal["operations"]:
        base = _root(operation)
        if base in seen:
            continue
        seen.add(base)
        with _base(base) as fd, ExitStack() as stack:
            try:
                child = _open(stack, fd, txid)
            except FileNotFoundError:
                continue
            binding = operation.get("quarantine")
            if binding and binding != {"root": str(base), "identity": _identity(child)}:
                raise SynoPhotosError("Unexpected quarantine directory.")
            os.rmdir(txid, dir_fd=fd)
            os.fsync(fd)
