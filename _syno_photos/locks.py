"""Locks implementation."""

import fcntl
import logging
import os
import stat

from . import settings
from .common import (
    SynoPhotosError,
    failure_code,
)
from .exit_codes import ExitCode

ROOT_UID = 0


class LockBusy(SynoPhotosError):
    """Only contention is retryable."""


class ProcessLock:
    """Hold the root-owned run-directory lock for one CLI invocation."""

    def __init__(self, dry_run=False):
        self.fd = None
        self.dry_run = dry_run

    @staticmethod
    def _open_run_directory():
        directory_flags = (
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        )
        run_fd = os.open(str(settings.current.run_dir), directory_flags)
        try:
            run_stat = os.fstat(run_fd)
            if not stat.S_ISDIR(run_stat.st_mode):
                raise SynoPhotosError(
                    "Run path is not a directory: " + str(settings.current.run_dir)
                )
            if run_stat.st_uid != ROOT_UID:
                raise SynoPhotosError(
                    "Run directory is not owned by root: "
                    + str(settings.current.run_dir)
                )
            if stat.S_IMODE(run_stat.st_mode) != 0o700:
                raise SynoPhotosError(
                    "Run directory must have mode 0700: "
                    + str(settings.current.run_dir)
                )
            return run_fd
        except Exception:
            os.close(run_fd)
            raise

    def _open_lock_file(self, run_fd):
        if self.dry_run:
            # Dry-run must not create or rewrite the lock file.
            flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
            return os.open(settings.current.lock_file.name, flags, dir_fd=run_fd)
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        return os.open(settings.current.lock_file.name, flags, 0o600, dir_fd=run_fd)

    @staticmethod
    def _validate_lock_file(fd):
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise SynoPhotosError(
                "Lock path is not a regular file: " + str(settings.current.lock_file)
            )
        if file_stat.st_uid != ROOT_UID:
            raise SynoPhotosError(
                "Lock file is not owned by root: " + str(settings.current.lock_file)
            )
        if file_stat.st_nlink != 1:
            raise SynoPhotosError(
                "Lock file must have exactly one hard link: "
                + str(settings.current.lock_file)
            )
        if stat.S_IMODE(file_stat.st_mode) != 0o600:
            raise SynoPhotosError(
                "Lock file must have mode 0600: " + str(settings.current.lock_file)
            )

    @staticmethod
    def _acquire(fd):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockBusy("The process lock is held by another operation.") from exc

    @failure_code(ExitCode.ERROR_LOCK)
    def __enter__(self):
        run_fd = self._open_run_directory()
        try:
            # Serialize the transition from no lock file to a persistent one.
            # A first dry run keeps the directory lock for its whole lifetime.
            self._acquire(run_fd)
            try:
                self.fd = self._open_lock_file(run_fd)
            except FileNotFoundError:
                if not self.dry_run:
                    raise
                self.fd = run_fd
                run_fd = None
                return self
            self._validate_lock_file(self.fd)
            self._acquire(self.fd)
            if not self.dry_run:
                os.ftruncate(self.fd, 0)
                os.write(self.fd, str(os.getpid()).encode("ascii"))
                os.fsync(self.fd)
            logging.debug(
                "Process lock acquired (PID %s).",
                os.getpid(),
            )

            return self

        except Exception:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
            raise
        finally:
            if run_fd is not None:
                os.close(run_fd)

    @failure_code(ExitCode.ERROR_CLEANUP)
    def __exit__(self, exc_type, exc, tb):
        if self.fd is None:
            return

        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            logging.debug("Process lock released.")
        except OSError as lock_error:
            logging.error(
                "Could not release process lock: %s",
                lock_error,
                extra={"exit_code": ExitCode.ERROR_CLEANUP},
            )
        finally:
            os.close(self.fd)
            self.fd = None
