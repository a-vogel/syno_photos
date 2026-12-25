"""Portable provisioning tests using temporary roots and simulated DSM responses."""

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import setup_syno_photos as setup
from _syno_photos import filesystem, settings
from _syno_photos import local_quarantine as local
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode


class SetupTests(unittest.TestCase):
    """Exercise all directory operations without requiring DSM or elevated access."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.paths = settings.Paths(
            root,
            root / "projects",
            root / "photo",
            root / "etc" / "albums",
            root / "etc" / "manifests",
            root / "run",
            root / "logs" / "setup.log",
        )
        self.paths.photos_root.mkdir(mode=0o700)
        self.paths.project_root.mkdir(mode=0o700)
        self.private = self.paths.photos_root / local.NAME
        original = os.fstat

        def owned(fd):
            info = list(original(fd))
            info[4:6] = [0, 0]
            return os.stat_result(info)

        for mock in (
            patch.object(settings, "current", self.paths),
            patch.object(os, "geteuid", return_value=0),
            patch.object(os, "fstat", side_effect=owned),
            patch.object(filesystem, "_btrfs_fsid", return_value=b"fs"),
            patch.object(filesystem, "_mount", return_value=1),
            patch.object(local, "check_linux_mode"),
            patch.object(setup, "check_linux_mode"),
            patch.object(os, "readlink", return_value="test"),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def test_setup_and_repeat(self):
        """Install both roots and preserve existing directories on a second run."""
        setup.install(self.paths, False)
        folders = (
            *settings.administrative_directories(self.paths),
            self.private,
            self.paths.project_root / local.NAME,
        )
        for folder in folders:
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            self.assertFalse(list(folder.iterdir()))
        with patch.object(os, "mkdir", side_effect=AssertionError), patch.object(
            os, "fchmod", side_effect=AssertionError
        ):
            setup.install(self.paths, False)

    def test_shared_logs(self):
        """Keep existing modes and unrelated files through preview and setup."""
        directory = self.paths.log_file.parent
        directory.mkdir()
        other = directory / "other.log"
        other.write_bytes(b"keep")
        for mode in (0o700, 0o750, 0o755):
            directory.chmod(mode)
            for preview in (True, False):
                setup.install(self.paths, preview)
                self.assertEqual(directory.stat().st_mode & 0o7777, mode)
                self.assertEqual(other.read_bytes(), b"keep")
                self.assertFalse(self.paths.log_file.exists())

    def test_unsafe_logs(self):
        """Reject group or other writers, special bits and incomplete owner access."""
        directory = self.paths.log_file.parent
        directory.mkdir()
        for mode in (0o775, 0o757, 0o777, 0o1755, 0o555):
            directory.chmod(mode)
            with self.assertRaisesRegex(SynoPhotosError, "Unsafe log"):
                setup.install(self.paths, False)
            self.assertFalse(self.paths.run_dir.exists())

    def test_log_acl(self):
        """An unverified DSM ACL must stop setup before any creation."""
        self.paths.log_file.parent.mkdir()
        self.paths.log_file.parent.chmod(0o755)
        with patch.object(
            setup, "check_linux_mode", side_effect=SynoPhotosError("ACL")
        ):
            with self.assertRaisesRegex(SynoPhotosError, "log directory"):
                setup.install(self.paths, False)
        self.assertFalse(self.paths.run_dir.exists())

    def test_shared_private_path(self):
        """An additional directory role keeps the stricter permissions."""
        for folder in (
            self.paths.run_dir,
            self.paths.manifest_dir,
            self.paths.album_config_dir,
        ):
            folder.mkdir(parents=True)
            folder.chmod(0o755)
            with self.assertRaisesRegex(SynoPhotosError, "0700"):
                setup.install(replace(self.paths, log_file=folder / "test.log"), True)
            folder.chmod(0o700)

    def test_dry_run(self):
        """No directories, locks, logs or journals during preflight."""
        before = set(self.paths.volume_root.rglob("*"))
        setup.install(self.paths, True)
        self.assertEqual(before, set(self.paths.volume_root.rglob("*")))

    def test_missing_share(self):
        """The installer must never create a DSM share."""
        self.paths.photos_root.rmdir()
        with self.assertRaises(SynoPhotosError):
            setup.install(self.paths, False)
        self.assertFalse(self.paths.photos_root.exists())
        self.assertFalse(self.paths.run_dir.exists())

    def test_unsafe_quarantine(self):
        """A late preflight failure must leave earlier targets untouched."""
        self.private.mkdir()
        self.private.chmod(0o750)
        with self.assertRaises(SynoPhotosError) as error:
            setup.install(self.paths, False)
        self.assertEqual(error.exception.code, ExitCode.ERROR_QUARANTINE)
        self.assertEqual(self.private.stat().st_mode & 0o777, 0o750)
        self.assertFalse(self.paths.run_dir.exists())
        self.assertFalse((self.paths.project_root / local.NAME).exists())

    def test_symlink(self):
        """Reject linked ancestors before touching the destination."""
        self.paths.album_config_dir.parent.symlink_to(self.paths.photos_root)
        with self.assertRaises(SynoPhotosError):
            setup.install(self.paths, False)
        self.assertFalse(list(self.paths.photos_root.iterdir()))

    def test_wrong_volume(self):
        """Do not provision a runtime directory on another filesystem."""
        self.paths.run_dir.mkdir(mode=0o700)
        with patch.object(
            filesystem, "_btrfs_fsid", side_effect=lambda p: p == self.paths.run_dir
        ):
            with self.assertRaises(SynoPhotosError):
                setup.install(self.paths, False)
        self.assertFalse(self.private.exists())

    def test_existing_journal(self):
        """Preserve interrupted transactions."""
        self.paths.run_dir.mkdir(mode=0o700)
        self.paths.journal_file.write_bytes(b"pending")
        with self.assertRaises(SynoPhotosError) as error:
            setup.install(self.paths, False)
        self.assertEqual(error.exception.code, ExitCode.ERROR_JOURNAL)
        self.assertEqual(self.paths.journal_file.read_bytes(), b"pending")
        self.assertFalse(self.private.exists())

    def test_nonempty_quarantine(self):
        """Never delete or take over unexpected data."""
        self.private.mkdir(mode=0o700)
        foreign = self.private / "foreign"
        foreign.write_bytes(b"keep")
        with self.assertRaises(SynoPhotosError):
            setup.install(self.paths, False)
        self.assertEqual(foreign.read_bytes(), b"keep")

    def test_configuration(self):
        """Reject missing and malformed settings before provisioning."""
        path = self.paths.volume_root / "settings.json"
        with self.assertLogs(level="ERROR"), patch.object(
            setup, "setup_console_logging"
        ):
            for data in (None, b"{}"):
                if data:
                    path.write_bytes(data)
                    path.chmod(0o600)
                self.assertEqual(
                    setup.main(["--config", str(path)]), ExitCode.ERROR_CONFIG
                )

    def test_privileges(self):
        """Privilege errors take precedence over opening the config."""
        with self.assertLogs(level="ERROR"), patch.object(
            os, "geteuid", return_value=123
        ), patch.object(setup, "setup_console_logging"):
            self.assertEqual(setup.main([]), ExitCode.ERROR_PRIVILEGES)

    def test_setup_hint(self):
        """The runtime suggests setup only for missing managed directories."""
        with self.assertRaisesRegex(SynoPhotosError, "setup_syno_photos"):
            settings.validate_directories(self.paths)
        with self.assertRaisesRegex(SynoPhotosError, "setup_syno_photos"):
            local.preflight(
                [
                    {
                        "action": "copy_to_photos",
                        "destination_root": self.paths.photos_root / "Album",
                        "relative_path": "x.jpg",
                    }
                ]
            )
