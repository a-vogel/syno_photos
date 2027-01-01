"""Portable provisioning tests using temporary roots and simulated DSM responses."""

import json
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


class SetupFixture(unittest.TestCase):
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
        ):
            mock.start()
            self.addCleanup(mock.stop)


class SetupTests(SetupFixture):
    """Check idempotence and rejection of unsafe installation paths."""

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


class InteractiveSetup(SetupFixture):
    """Drive the setup entry point with disposable shares and no real DSM calls."""

    def setUp(self):
        super().setUp()
        self.root = self.paths.volume_root
        self.base = self.root / "custom"
        self.output = self.base / "etc/syno_photos.json"
        self.project = self.paths.project_root
        self.photos = self.paths.photos_root
        self.answers = ["", "", "projects", "photo"] + [""] * 8
        for mock in (
            patch.object(settings, "parse_volume", return_value=self.root),
            patch.object(setup, "setup_console_logging"),
            patch.dict(os.environ, DRY_RUN="0"),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def invoke(self, answers, *args):
        """Use the same arguments and confirmation as an interactive user."""
        with patch("builtins.input", side_effect=answers):
            return setup.main(["--interactive", *args])

    def test_quoted_log_path(self):
        """Retry a shell-quoted path and accept the same path without quotes."""
        log = self.base / "My Logs" / "Photos log"
        self.answers[8:9] = [f"'{log}'", "", str(log)]
        self.assertEqual(self.invoke(self.answers + ["y"]), 0)
        self.assertEqual(settings.load(self.output).log_file, log)

    def test_full_verification(self):
        """Full mode goes directly to confirmation without an interval."""
        self.assertEqual(self.invoke(self.answers[:-2] + ["full", "yes"]), 0)
        self.assertEqual(settings.load(self.output).verification.mode, "full")
        self.assertEqual(
            json.loads(self.output.read_text())["verification"], {"mode": "full"}
        )

    def test_retry_verification(self):
        """Repeat only the invalid prompt and save the interval as an integer."""
        answers = self.answers[:-2] + [
            "unknown",
            "Adaptive",
            "0",
            "-2",
            "1.5",
            "1_2",
            "12",
            "yes",
        ]
        self.assertEqual(self.invoke(answers), 0)
        self.assertEqual(
            settings.load(self.output).verification,
            settings.Verification("adaptive", 12),
        )

    def test_create_settings(self):
        """Defaults produce usable settings and repeatable unattended setup."""
        self.assertEqual(self.invoke(self.answers + ["y"]), 0)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        paths = settings.load(self.output)
        self.assertIsNone(paths.scheduler_task)
        self.assertEqual(paths.verification, settings.Verification("adaptive", 24))
        self.assertFalse(paths.cache_dir.exists())
        self.assertEqual(paths.run_dir, self.base / "run")
        self.assertEqual(paths.log_file, self.base / "log/synology-photos.log")
        self.assertFalse(paths.log_file.exists())
        for folder in settings.administrative_directories(paths):
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        for root in (self.project, self.photos):
            self.assertTrue((root / local.NAME).is_dir())
        self.assertEqual(setup.main(["--config", str(self.output)]), 0)

    def test_no_changes(self):
        """Preview, default refusal and cancellation leave no installation."""
        before = list(self.root.rglob("*"))
        self.assertEqual(self.invoke(self.answers, "--dry-run"), 0)
        with patch.dict(os.environ, DRY_RUN="1"):
            self.assertEqual(self.invoke(self.answers), 0)
        self.assertEqual(self.invoke(self.answers + [""]), 0)
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.invoke([EOFError()]), ExitCode.ERROR_ARGUMENTS)
        self.assertEqual(before, list(self.root.rglob("*")))

    def test_custom_paths(self):
        """Retry invalid values, resolve defaults and only query the chosen task."""
        base = self.root / "New setup"
        output = self.root / "other/etc/private.json"
        answers = [
            "",
            "relative",
            str(base),
            "../projects",
            "projects",
            "/photo",
            "photo",
            str(self.photos / "blocked"),
            "",
            str(base / "etc/syno_photos_albums"),
            "",
            "/run",
            "",
            "",
            "Test task",
            "adaptive",
            "6",
            "yes",
        ]
        with patch("_syno_photos.scheduler.get_task") as get, patch(
            "_syno_photos.scheduler.change"
        ) as change:
            self.assertEqual(self.invoke(answers, "--config", str(output)), 0)
        get.assert_called_once_with("Test task")
        change.assert_not_called()
        paths = settings.load(output)
        self.assertEqual(paths.scheduler_task, "Test task")
        self.assertEqual(paths.verification, settings.Verification("adaptive", 6))
        self.assertEqual(paths.run_dir, base / "run")
        self.assertEqual(paths.manifest_dir, base / "etc/syno_photos_manifests")

    def test_existing_settings(self):
        """Refuse an explicit occupied destination before prompting."""
        path = self.root / "existing.json"
        path.write_bytes(b"keep")
        with self.assertLogs(level="ERROR"):
            self.assertEqual(
                self.invoke([], "--config", str(path)), ExitCode.ERROR_CONFIG
            )
        self.assertEqual(path.read_bytes(), b"keep")
        self.assertFalse(self.base.exists())

    def test_confirmation_drift(self):
        """Recheck the plan before creating any directories."""
        answers = iter(self.answers)

        def answer(prompt):
            if "Proceed" in prompt:
                self.base.mkdir(mode=0o700)
                return "yes"
            return next(answers)

        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.invoke(answer), ExitCode.ERROR_DIRECTORY)
        self.assertFalse(self.output.exists())
        self.assertFalse((self.photos / local.NAME).exists())

    def test_publish_race(self):
        """An existing file at publication time always wins."""
        link = os.link

        def competing_link(source, destination, **kwargs):
            self.output.write_bytes(b"keep")
            link(source, destination, **kwargs)

        with patch("os.link", competing_link), self.assertLogs(level="ERROR"):
            self.assertEqual(
                self.invoke(self.answers + ["yes"]), ExitCode.ERROR_FILESYSTEM
            )
        self.assertEqual(self.output.read_bytes(), b"keep")

    def test_separate_base(self):
        """Keep runtime data on the data volume with an external admin base."""
        with tempfile.TemporaryDirectory() as external:
            base = Path(external).resolve() / "custom"
            answers = self.answers.copy()
            answers[1] = str(base)
            self.assertEqual(self.invoke(answers + ["yes"]), 0)
            paths = settings.load(base / "etc/syno_photos.json")
            self.assertEqual(paths.run_dir, self.root / "custom/run")
            self.assertEqual(paths.album_config_dir, base / "etc/syno_photos_albums")
            self.assertEqual(paths.log_file.parent, base / "log")

    def test_existing_link(self):
        """Reject dangling settings links without creating the target."""
        link = self.root / "settings.json"
        link.symlink_to(self.output)
        with self.assertLogs(level="ERROR"):
            self.assertEqual(
                self.invoke([], "--config", str(link)), ExitCode.ERROR_CONFIG
            )
        self.assertTrue(link.is_symlink())
        self.assertFalse(self.base.exists())
