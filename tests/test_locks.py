"""Exercise real advisory locks in an isolated runtime directory."""

import os
import stat
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from _syno_photos import locks, settings
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode
from _syno_photos.locks import ProcessLock


class ProcessLockTests(unittest.TestCase):
    """Cover fresh installations, contention and lock file ownership checks."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        template = Path(__file__).resolve().parents[1] / "syno_photos.json"
        config = self.root / "settings.json"
        config.write_bytes(template.read_bytes())
        config.chmod(0o600)
        paths = replace(settings.load(config), run_dir=self.root)
        self.lock = paths.lock_file
        if os.geteuid() != 0:
            owner = patch.object(locks, "ROOT_UID", os.geteuid())
            owner.start()
            self.addCleanup(owner.stop)
        active = patch.object(settings, "current", paths)
        active.start()
        self.addCleanup(active.stop)

    def assert_busy(self, dry_run):
        """A competing invocation must stop with the documented status."""
        with self.assertRaises(SynoPhotosError) as error:
            with ProcessLock(dry_run=dry_run):
                self.fail("Concurrent lock granted")
        self.assertEqual(error.exception.code, ExitCode.ERROR_LOCK)
        self.assertIn("held by another operation", str(error.exception))

    def test_first_dry_run(self):
        """Keep a fresh dry run exclusive without creating a lock file."""
        with ProcessLock(dry_run=True):
            self.assert_busy(True)
            self.assert_busy(False)
        self.assertFalse(self.lock.exists())
        with ProcessLock():
            self.assertEqual(stat.S_IMODE(self.lock.stat().st_mode), 0o600)
            self.assertEqual(self.lock.read_text(), str(os.getpid()))
            self.assert_busy(True)
            self.assert_busy(False)

    def test_existing_lock(self):
        """Dry runs must leave an existing PID unchanged."""
        self.lock.touch(mode=0o600)
        self.lock.write_text("previous")
        with ProcessLock(dry_run=True):
            self.assert_busy(False)
        self.assertEqual(self.lock.read_text(), "previous")

    def test_unsafe_permissions(self):
        """Refuse an unsafe lock file without rewriting it."""
        self.lock.write_text("previous")
        self.lock.chmod(0o644)
        with self.assertRaises(SynoPhotosError) as error:
            with ProcessLock():
                self.fail("Unsafe lock accepted")
        self.assertEqual(error.exception.code, ExitCode.ERROR_LOCK)
        self.assertEqual(self.lock.read_text(), "previous")
