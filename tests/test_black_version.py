"""Regression tests for the development-only Black dependency update."""

import re
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from tools import sync_black_version as sync


class BlackVersionTests(unittest.TestCase):
    """Use the actual hook configuration and isolated copies for CLI tests."""

    def test_current(self):
        """Keep the live config consistent without rewriting unrelated hooks."""
        text = sync.CONFIG.read_text(encoding="utf-8")
        self.assertEqual(sync.synchronize(text), text)

    def test_revision(self):
        """Handle a version prefix and preserve the rest of the file."""
        original = sync.CONFIG.read_text(encoding="utf-8")
        mirror = "  - repo: https://github.com/psf/black-pre-commit-mirror"
        before, tail = original.split(mirror)
        rest = tail.split("\n", 2)[2]
        text = before + mirror + "\n    rev: v99.1.2rc1\n" + rest
        updated = sync.synchronize(text)
        self.assertIn("[black==99.1.2rc1]", updated)
        self.assertEqual(sync.synchronize(updated), updated)
        self.assertEqual(text.split("black==")[0], updated.split("black==")[0])

    def test_invalid(self):
        """Never guess when a hook or version is missing or ambiguous."""
        text = sync.CONFIG.read_text(encoding="utf-8")
        for broken in (
            text + text,
            text.replace("black==", "black>="),
            text.replace("id: blacken-docs", "id: another"),
            text.replace("psf/black-pre-commit-mirror", "other/repo"),
        ):
            with self.assertRaises(ValueError):
                sync.synchronize(broken)

    def test_check_only(self):
        """Check reports drift without writing. Updating fixes only the pin."""
        text = sync.CONFIG.read_text(encoding="utf-8")
        stale = re.sub(r"black==[^\]]+", "black==0.0.0", text)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(stale, encoding="utf-8")
            with patch.object(sync, "CONFIG", path), redirect_stderr(StringIO()):
                with patch("sys.argv", ["sync", "--check"]), self.assertRaises(
                    SystemExit
                ) as error:
                    sync.main()
                self.assertEqual(error.exception.code, 1)
                self.assertEqual(path.read_text(encoding="utf-8"), stale)
                with patch("sys.argv", ["sync"]):
                    sync.main()
                self.assertEqual(path.read_text(encoding="utf-8"), text)
