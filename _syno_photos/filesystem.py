"""Filesystem implementation."""

import ctypes
import fcntl
import hashlib
import logging
import os
import re
import stat
import subprocess
from pathlib import Path

from . import settings
from .common import (
    SynoPhotosError,
    failure_code,
)
from .exit_codes import ExitCode

SYNOACLTOOL = "/usr/syno/bin/synoacltool"


def check_linux_mode(fd):
    """Require the DSM Linux-mode signature for a directory."""

    def query(option):
        return subprocess.run(
            [SYNOACLTOOL, option, f"/proc/self/fd/{fd}"],
            pass_fds=(fd,),
            capture_output=True,
            text=True,
            check=False,
        )

    try:
        archive = query("-get-archive")
        if (
            archive.returncode != 0
            or archive.stdout.strip() != "Archive: None"
            or archive.stderr.strip()
        ):
            raise SynoPhotosError("Expected a directory in Linux mode (Archive: None).")
        acl = query("-get")
    except (OSError, UnicodeError) as exc:
        raise SynoPhotosError(f"Cannot verify directory ACL: {exc}") from exc
    message = (acl.stdout + "\n" + acl.stderr).strip()
    if acl.returncode != 255 or not re.fullmatch(
        r"(?:\(synoacltool\.c,\s*[0-9]+\)\s*)?It's Linux mode", message
    ):
        raise SynoPhotosError("DSM did not confirm Linux mode for the directory.")


def enforce_inherited_synology_acl(path, parent_fd=None):
    """Apply the parent DSM ACL inheritance to a newly-created object."""
    path = Path(path)
    parent = path.parent

    try:
        run_options = {}
        if parent_fd is not None:
            run_options["pass_fds"] = (parent_fd,)

        result = subprocess.run(
            [SYNOACLTOOL, "-get-archive", str(parent)],
            check=True,
            capture_output=True,
            text=True,
            **run_options,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SynoPhotosError(f"Cannot inspect parent ACL for {path}: {exc}") from exc

    if "is_support_ACL" not in result.stdout:
        return False

    try:
        subprocess.run(
            [SYNOACLTOOL, "-enforce-inherit", str(path)],
            check=True,
            capture_output=True,
            text=True,
            **run_options,
        )
        result = subprocess.run(
            [SYNOACLTOOL, "-get", str(path)],
            check=True,
            capture_output=True,
            text=True,
            **run_options,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SynoPhotosError(
            f"Cannot enforce inherited ACL for {path}: {exc}"
        ) from exc

    if "ACL version:" not in result.stdout:
        raise SynoPhotosError(f"Inherited DSM ACL is missing after creation: {path}")

    return True


def file_matches_metadata(path, metadata):
    """Return whether an existing file matches the recorded metadata."""
    path = Path(path)
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    try:
        verify_file_metadata(path, metadata)
        return True
    except SynoPhotosError:
        return False


def safe_component(value, description):
    """Validate one path component against traversal and separator input."""
    if not isinstance(value, str) or not value.strip():
        raise SynoPhotosError(description + " must not be empty.")

    if value in (".", ".."):
        raise SynoPhotosError("Invalid path component: " + description)

    if "/" in value or "\\" in value:
        raise SynoPhotosError("Invalid path component: " + description)

    if "\x00" in value:
        raise SynoPhotosError("Null byte in path component: " + description)

    return value


@failure_code(ExitCode.ERROR_DIRECTORY)
def open_directory_nofollow(path):
    """
    Open an absolute directory path component by component.

    No symbolic links are followed. Returns an open directory
    file descriptor owned by the caller.
    """
    path = Path(path)

    if not path.is_absolute():
        raise SynoPhotosError(f"Directory path must be absolute: {path}")

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)

    current_fd = None

    try:
        current_fd = os.open("/", flags)

        for component in path.parts[1:]:
            next_fd = os.open(
                component,
                flags,
                dir_fd=current_fd,
            )

            os.close(current_fd)
            current_fd = next_fd

        return current_fd

    except OSError as exc:
        if current_fd is not None:
            os.close(current_fd)

        raise SynoPhotosError(f"Cannot safely open directory {path}: {exc}") from exc


def _btrfs_fsid(directory):
    # Linux BTRFS_IOC_FS_INFO returns a 1 KiB struct. Its 16-byte FSID
    # follows two u64 fields and is shared by subvolumes unlike st_dev.
    fd = open_directory_nofollow(directory)
    try:
        info = bytearray(1024)
        fcntl.ioctl(fd, 0x8400941F, info)
        return bytes(info[16:32])
    except OSError as exc:
        raise SynoPhotosError(
            f"Cannot verify Btrfs filesystem for {directory}: {exc}"
        ) from exc
    finally:
        os.close(fd)


@failure_code(ExitCode.ERROR_DIRECTORY)
def validate_data_volume(*directories, volume=None):
    """Check actual Btrfs identities, including mounts below the volume root."""
    if volume is None:
        volume = settings.current.volume_root
    expected = _btrfs_fsid(volume)
    for directory in directories:
        if _btrfs_fsid(directory) != expected:
            raise SynoPhotosError(
                f"{directory} is not on the same Btrfs filesystem as {volume}"
            )


def open_parent_directory_nofollow(root_fd, relative_path, create=False):
    """
    Open the parent directory of a relative file path.

    All directory traversal is relative to root_fd and refuses
    symbolic links. If create=True, missing directories are created.

    Returns:
        (parent_fd, filename)

    The caller owns parent_fd and must close it.
    """
    relative_path = Path(relative_path)

    if relative_path.is_absolute() or not relative_path.parts:
        raise SynoPhotosError(f"Invalid relative file path: {relative_path}")

    components = relative_path.parts

    for component in components:
        safe_component(component, "relative path component")

    current_fd = os.dup(root_fd)

    directory_flags = (
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    )

    try:
        for component in components[:-1]:
            try:
                next_fd = os.open(
                    component,
                    directory_flags,
                    dir_fd=current_fd,
                )

            except FileNotFoundError:
                if not create:
                    raise

                try:
                    os.mkdir(
                        component,
                        mode=0o777,
                        dir_fd=current_fd,
                    )
                    enforce_inherited_synology_acl(
                        Path("/proc/self/fd") / str(current_fd) / component,
                        parent_fd=current_fd,
                    )
                    os.fsync(current_fd)

                    logging.info(
                        "Created destination directory: %s",
                        component,
                    )

                except FileExistsError:
                    pass

                next_fd = os.open(
                    component,
                    directory_flags,
                    dir_fd=current_fd,
                )

            os.close(current_fd)
            current_fd = next_fd

        return current_fd, components[-1]

    except Exception:
        os.close(current_fd)
        raise


def _mount(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return int(line.split()[1])
    raise SynoPhotosError("Cannot determine the quarantine mount.")


def check_boundary(root_fd, target_fd):
    """Reject nested subvolumes and bind mounts before renaming."""
    if os.fstat(root_fd).st_dev != os.fstat(target_fd).st_dev or _mount(
        root_fd
    ) != _mount(target_fd):
        raise SynoPhotosError("Quarantine crosses a subvolume or mount boundary.")


def move_durable(source, name, target, new_name):
    """Persist both sides of a non-overwriting move, with no EXDEV fallback."""
    check_boundary(source, target)
    rename_noreplace_at(source, name, target, new_name)
    os.fsync(source)
    os.fsync(target)


def rename_noreplace_at(
    source_dir_fd,
    source_name,
    destination_dir_fd,
    destination_name,
):
    """
    Atomically rename a directory entry without replacing a target.

    Both directory descriptors must refer to open directories.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = libc.renameat2

    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int

    result = renameat2(
        source_dir_fd,
        os.fsencode(source_name),
        destination_dir_fd,
        os.fsencode(destination_name),
        1,  # RENAME_NOREPLACE
    )

    if result != 0:
        error_number = ctypes.get_errno()
        raise OSError(
            error_number,
            os.strerror(error_number),
            f"{source_name} -> {destination_name}",
        )


def _validate_operation_component(
    root, relative_path, current, index, allow_missing_leaf
):
    component = relative_path.parts[index]
    current = current / component
    try:
        current_stat = current.lstat()
    except FileNotFoundError as exc:
        if index == len(relative_path.parts) - 1 and not allow_missing_leaf:
            raise SynoPhotosError(f"Expected file is missing: {current}") from exc
        return root / relative_path, True
    if stat.S_ISLNK(current_stat.st_mode):
        raise SynoPhotosError(f"Symlink in operation path: {current}")
    is_leaf = index == len(relative_path.parts) - 1
    if not is_leaf and not stat.S_ISDIR(current_stat.st_mode):
        raise SynoPhotosError(f"Non-directory path component: {current}")
    if is_leaf and not stat.S_ISREG(current_stat.st_mode):
        raise SynoPhotosError(f"Operation target is not a regular file: {current}")
    return current, False


@failure_code(ExitCode.ERROR_INTEGRITY)
def validate_operation_path(root, relative_path, allow_missing_leaf=True):
    """
    Validate a path below root without following symlinks.

    Every existing component must be a real directory.
    The leaf, if present, must be a regular file.

    If a component is missing, return the complete target path.
    """
    root = Path(root)
    relative_path = Path(relative_path)

    if relative_path.is_absolute() or not relative_path.parts:
        raise SynoPhotosError(f"Invalid relative operation path: {relative_path}")

    current = root

    try:
        root_stat = current.lstat()

        if not stat.S_ISDIR(root_stat.st_mode):
            raise SynoPhotosError(f"Operation root is not a real directory: {root}")

        for index, component in enumerate(relative_path.parts):
            safe_component(component, "operation path component")
            current, missing = _validate_operation_component(
                root, relative_path, current, index, allow_missing_leaf
            )
            if missing:
                # Return the complete target, not the first missing parent.
                return current

        return current

    except OSError as exc:
        raise SynoPhotosError(
            f"Could not validate operation path below {root}: {exc}"
        ) from exc


@failure_code(ExitCode.ERROR_DIRECTORY)
def ensure_parent_directories(root, relative_path):
    """Create missing parents using descriptor-relative no-follow traversal."""
    root = Path(root)
    relative_path = Path(relative_path)

    if relative_path.is_absolute() or not relative_path.parts:
        raise SynoPhotosError(f"Invalid relative directory path: {relative_path}")

    root_fd = open_directory_nofollow(root)
    try:
        parent_fd, _ = open_parent_directory_nofollow(
            root_fd, relative_path, create=True
        )
        os.close(parent_fd)
        return root / relative_path.parent
    except OSError as exc:
        raise SynoPhotosError(
            f"Could not prepare destination directories below {root}: {exc}"
        ) from exc
    finally:
        os.close(root_fd)


@failure_code(ExitCode.ERROR_INTEGRITY)
def verify_open_file_metadata(file_fd, expected, description):
    """Hash and verify an open regular file against expected metadata."""
    info = os.fstat(file_fd)
    if not stat.S_ISREG(info.st_mode):
        raise SynoPhotosError(f"Not a regular file: {description}")
    digest = hashlib.sha256()
    os.lseek(file_fd, 0, os.SEEK_SET)
    while True:
        chunk = os.read(file_fd, 1024 * 1024)
        if not chunk:
            break
        digest.update(chunk)
    final = os.fstat(file_fd)
    for key, actual in (
        ("size", final.st_size),
        ("mtime_ns", final.st_mtime_ns),
        ("sha256", digest.hexdigest()),
        ("device", final.st_dev),
        ("inode", final.st_ino),
    ):
        if key in expected and expected[key] != actual:
            raise SynoPhotosError(
                f"File no longer matches inventory: {description} " f"(mismatch: {key})"
            )
    if (info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev) != (
        final.st_size,
        final.st_mtime_ns,
        final.st_ino,
        final.st_dev,
    ):
        raise SynoPhotosError(f"File changed while being verified: {description}")
    return True


def check_no_symlinks(path):
    """Reject an absolute path containing a symbolic-link component."""
    path = Path(path)

    if not path.is_absolute():
        raise SynoPhotosError("Path must be absolute: " + str(path))

    current = Path(path.anchor)

    for part in path.parts[1:]:
        current = current / part

        if current.is_symlink():
            raise SynoPhotosError("Symbolic link not allowed: " + str(current))


def checked_project(raw_path, description):
    """Resolve and validate a configured project directory."""
    return checked_relative_directory(
        settings.current.project_root, raw_path, description
    )


def checked_photos_target(raw_path):
    """Resolve a relative album target below the Photos root."""
    return checked_relative_directory(
        settings.current.photos_root, raw_path, "Photos target"
    )


@failure_code(ExitCode.ERROR_DIRECTORY)
def checked_relative_directory(parent, relative_path, description):
    """Resolve a nonempty relative path below its configured parent."""
    if not isinstance(relative_path, str) or not relative_path:
        raise SynoPhotosError("Invalid relative path: " + description)

    if relative_path.startswith("/"):
        raise SynoPhotosError("Absolute paths are not allowed: " + description)

    parts = relative_path.split("/")

    if any(part in ("", ".", "..") for part in parts):
        raise SynoPhotosError("Invalid relative path: " + description)

    current = parent

    for part in parts:
        safe_component(part, description)
        current = current / part

    check_no_symlinks(current)

    if not current.is_dir():
        raise SynoPhotosError(description + " does not exist: " + str(current))

    if not os.access(str(current), os.R_OK | os.X_OK):
        raise SynoPhotosError(
            description + " is not readable or accessible: " + str(current)
        )

    resolved = current.resolve(strict=True)
    resolved_parent = parent.resolve(strict=True)

    try:
        resolved.relative_to(resolved_parent)
    except ValueError as exc:
        raise SynoPhotosError(
            description + " is outside its parent directory: " + str(resolved)
        ) from exc

    return resolved


@failure_code(ExitCode.ERROR_DIRECTORY)
def checked_child_directory(parent, folder_name, description):
    """Validate a readable directory that is an immediate child of parent."""
    folder_name = safe_component(folder_name, description)

    child = parent / folder_name

    check_no_symlinks(child)

    if not child.is_dir():
        raise SynoPhotosError(description + " does not exist: " + str(child))

    if not os.access(str(child), os.R_OK | os.X_OK):
        raise SynoPhotosError(
            description + " is not readable or accessible: " + str(child)
        )

    return child.resolve(strict=True)


@failure_code(ExitCode.ERROR_INTEGRITY)
def verify_file_metadata(path, expected):
    """
    Verify that a file matches the metadata recorded in the plan.
    """
    path = Path(path)

    try:
        initial_stat = path.lstat()

        if not stat.S_ISREG(initial_stat.st_mode):
            raise SynoPhotosError(f"Not a regular file: {path}")

        with path.open("rb") as handle:
            opened_stat = os.fstat(handle.fileno())

            if (
                initial_stat.st_dev != opened_stat.st_dev
                or initial_stat.st_ino != opened_stat.st_ino
            ):
                raise SynoPhotosError(f"File changed while being opened: {path}")

            file_hash = hashlib.sha256()

            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                file_hash.update(chunk)

            final_stat = os.fstat(handle.fileno())

        if (
            opened_stat.st_size != final_stat.st_size
            or opened_stat.st_mtime_ns != final_stat.st_mtime_ns
            or opened_stat.st_ino != final_stat.st_ino
            or opened_stat.st_dev != final_stat.st_dev
        ):
            raise SynoPhotosError(f"File changed during metadata verification: {path}")

        actual = {
            "size": final_stat.st_size,
            "mtime_ns": final_stat.st_mtime_ns,
            "sha256": file_hash.hexdigest(),
        }

        for key in ("size", "mtime_ns", "sha256"):
            if actual[key] != expected[key]:
                raise SynoPhotosError(
                    f"File no longer matches initial inventory: {path} "
                    f"(mismatch: {key})"
                )

        return True

    except OSError as exc:
        raise SynoPhotosError(f"Could not verify file metadata: {path}: {exc}") from exc


@failure_code(ExitCode.ERROR_INTEGRITY)
def _validate_copy_source(source_fd, source, expected_source):
    source_stat = os.fstat(source_fd)
    if not stat.S_ISREG(source_stat.st_mode):
        raise SynoPhotosError(f"Copy source is not a regular file: {source}")
    if expected_source is not None:
        identities = (
            ("device", source_stat.st_dev),
            ("inode", source_stat.st_ino),
            ("size", source_stat.st_size),
            ("mtime_ns", source_stat.st_mtime_ns),
        )
        for key, actual in identities:
            if key in expected_source and expected_source[key] != actual:
                raise SynoPhotosError(f"Copy source identity changed: {source} ({key})")
    return source_stat


def _hash_open_file(file_fd):
    digest = hashlib.sha256()
    while True:
        chunk = os.read(file_fd, 1024 * 1024)
        if not chunk:
            break
        digest.update(chunk)
    return digest


def _copy_and_verify_reflink(copy_state):
    source = copy_state["source"]
    source_fd = copy_state["source_fd"]
    temp_fd = copy_state["temp_fd"]
    destination_parent_fd = copy_state["destination_parent_fd"]
    temp_name = copy_state["temp_name"]
    source_stat = copy_state["source_stat"]
    expected_source = copy_state["expected_source"]
    fcntl.ioctl(temp_fd, 0x40049409, source_fd)  # FICLONE
    os.utime(
        temp_name,
        ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns),
        dir_fd=destination_parent_fd,
        follow_symlinks=False,
    )
    os.fsync(temp_fd)
    os.lseek(source_fd, 0, os.SEEK_SET)
    os.lseek(temp_fd, 0, os.SEEK_SET)
    source_hash = _hash_open_file(source_fd)
    copied_hash = _hash_open_file(temp_fd)
    if source_hash.digest() != copied_hash.digest():
        raise SynoPhotosError(f"Reflink copy verification failed: {source}")
    if (
        expected_source is not None
        and expected_source.get("sha256") is not None
        and source_hash.hexdigest() != expected_source["sha256"]
    ):
        raise SynoPhotosError(f"Copy source no longer matches inventory: {source}")
    current_source = os.fstat(source_fd)
    if (
        current_source.st_dev,
        current_source.st_ino,
        current_source.st_size,
        current_source.st_mtime_ns,
    ) != (
        source_stat.st_dev,
        source_stat.st_ino,
        source_stat.st_size,
        source_stat.st_mtime_ns,
    ):
        raise SynoPhotosError(f"Source changed during copy: {source}")


def _existing_copy_destination(parent_fd, destination, replace, expected):
    try:
        existing = os.stat(destination.name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        existing = None
    if existing is not None and not replace:
        raise SynoPhotosError(
            f"Destination appeared before installation: {destination}"
        )
    if expected is not None and existing is None:
        raise SynoPhotosError(
            f"Destination disappeared before replacement: {destination}"
        )
    if expected is not None and existing is not None:
        if (existing.st_dev, existing.st_ino) != (
            expected.get("device"),
            expected.get("inode"),
        ):
            raise SynoPhotosError(f"Destination identity changed: {destination}")
    return existing


def _install_copy_temp(install_state):
    private = install_state["private_fd"]
    parent_fd = install_state["parent_fd"]
    temp_name = install_state["temp_name"]
    destination = install_state["destination"]
    existing = install_state["existing"]
    replace = install_state["replace"]
    replace_quarantine_name = install_state["replace_quarantine_name"]
    expected_destination = install_state["expected_destination"]
    if replace and existing is not None:
        if replace_quarantine_name is None:
            os.replace(
                temp_name,
                destination.name,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
            )
            return

        move_durable(parent_fd, destination.name, private, replace_quarantine_name)
        moved = os.stat(
            replace_quarantine_name,
            dir_fd=private,
            follow_symlinks=False,
        )
        if expected_destination is not None and (
            moved.st_dev,
            moved.st_ino,
        ) != (
            expected_destination.get("device"),
            expected_destination.get("inode"),
        ):
            move_durable(private, replace_quarantine_name, parent_fd, destination.name)
            raise SynoPhotosError("Destination changed during replacement.")
        os.fsync(parent_fd)
        try:
            rename_noreplace_at(parent_fd, temp_name, parent_fd, destination.name)
        except Exception:
            move_durable(
                private,
                replace_quarantine_name,
                parent_fd,
                destination.name,
            )
            os.fsync(parent_fd)
            raise
        return

    rename_noreplace_at(parent_fd, temp_name, parent_fd, destination.name)


def _validate_copy_options(options):
    accepted = {
        "expected_source",
        "expected_destination",
        "private_fd",
        "replace_quarantine_name",
        "temporary_name",
        "on_temp_created",
    }
    unknown = next((name for name in options if name not in accepted), None)
    if unknown is not None:
        raise TypeError(
            "copy_file_atomic() got an unexpected keyword argument " f"'{unknown}'"
        )


@failure_code(ExitCode.ERROR_COPY)
def copy_file_atomic(  # pylint: disable=too-many-locals
    source, destination, replace=False, **options
):
    """
    Copy a file using cp with reflink and timestamp preservation.

    The file is first copied to a temporary file in the destination
    directory. Only after a successful copy is it atomically moved
    to the final destination.
    """
    source = Path(source)
    destination = Path(destination)
    _validate_copy_options(options)
    source_parent_fd = destination_parent_fd = None
    source_fd = temp_fd = None
    installed_identity = None
    temp_name = options.get("temporary_name") or (
        ".syno_photos_copy_" + os.urandom(16).hex() + ".tmp"
    )
    safe_component(temp_name, "copy temporary filename")
    try:
        source_parent_fd = open_directory_nofollow(source.parent)
        destination_parent_fd = open_directory_nofollow(destination.parent)
        source_fd = os.open(
            source.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=source_parent_fd
        )
        source_stat = _validate_copy_source(
            source_fd, source, options.get("expected_source")
        )
        if options.get("private_fd") is not None:
            check_boundary(options["private_fd"], destination_parent_fd)
        temp_fd = os.open(
            temp_name,
            os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
            dir_fd=destination_parent_fd,
        )
        on_temp_created = options.get("on_temp_created")
        if on_temp_created is not None:
            temp_stat = os.fstat(temp_fd)
            on_temp_created(temp_name, [temp_stat.st_dev, temp_stat.st_ino])
        enforce_inherited_synology_acl(
            Path("/proc/self/fd") / str(destination_parent_fd) / temp_name,
            parent_fd=destination_parent_fd,
        )
        _copy_and_verify_reflink(
            {
                "source": source,
                "source_fd": source_fd,
                "temp_fd": temp_fd,
                "destination_parent_fd": destination_parent_fd,
                "temp_name": temp_name,
                "source_stat": source_stat,
                "expected_source": options.get("expected_source"),
            }
        )
        existing = _existing_copy_destination(
            destination_parent_fd,
            destination,
            replace,
            options.get("expected_destination"),
        )
        _install_copy_temp(
            {
                "parent_fd": destination_parent_fd,
                "temp_name": temp_name,
                "destination": destination,
                "existing": existing,
                "replace": replace,
                "private_fd": options.get("private_fd"),
                "replace_quarantine_name": options.get("replace_quarantine_name"),
                "expected_destination": options.get("expected_destination"),
            }
        )
        temp_name = None
        installed_stat = os.fstat(temp_fd)
        installed_identity = [installed_stat.st_dev, installed_stat.st_ino]
        os.fsync(destination_parent_fd)
    except OSError as exc:
        raise SynoPhotosError(
            f"Descriptor-based copy failed {source} -> {destination}: {exc}"
        ) from exc
    finally:
        if temp_fd is not None:
            os.close(temp_fd)
        if source_fd is not None:
            os.close(source_fd)
        if (
            temp_name is not None
            and temp_fd is not None
            and options.get("private_fd") is None
        ):
            try:
                os.unlink(temp_name, dir_fd=destination_parent_fd)
            except FileNotFoundError:
                pass
        if destination_parent_fd is not None:
            os.close(destination_parent_fd)
        if source_parent_fd is not None:
            os.close(source_parent_fd)
    return installed_identity
