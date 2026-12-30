"""Portable regression tests for synchronization preflight and planning."""

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from _syno_photos import inventory, planning
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode


class EmptySourceTests(unittest.TestCase):
    """Use real directories and stable manifest IDs without DSM dependencies."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.target = self.root / "Photos"
        self.target.mkdir()
        sources = {}
        for name in ("primary", "secondary_007", "secondary_012", "upload"):
            folder = self.root / name
            folder.mkdir()
            sources[name] = {"kind": name.partition("_")[0], "path": str(folder)}
        self.manifest = {"sources": sources, "files": {}}

    def plan(self):
        """Use the same inventory and plan as a scheduled sync."""
        sources, photos = inventory.inventory_sync_state(
            {"target": self.target}, self.manifest
        )
        return planning.build_sync_plan(self.manifest, sources, photos)

    def test_empty_album_then_first_upload(self):
        """Empty sources must not prevent a first Photos upload."""
        self.assertEqual(self.plan()["manifest"]["files"], {})
        (self.target / "photo.jpg").write_bytes(b"photo")
        plan = self.plan()
        self.assertEqual(len(plan["copy_to_uploads"]), 1)
        self.assertEqual(plan["manifest"]["files"]["photo.jpg"]["source_id"], "upload")

    def _check_owner(self, owner):
        original = self.root / owner / "item.jpg"
        original.write_bytes(b"media")
        (self.target / original.name).write_bytes(b"media")
        self.manifest = self.plan()["manifest"]
        self.assertEqual(self.plan()["unchanged"], [original.name])
        original.unlink()
        with self.assertRaises(SynoPhotosError) as error:
            self.plan()
        self.assertEqual(error.exception.code, ExitCode.ERROR_INVENTORY)
        self.assertIn(owner, str(error.exception))

    def test_tracked_primary(self):
        """Unused secondary sources are fine but an emptied primary is not."""
        self._check_owner("primary")

    def test_tracked_secondary(self):
        """Only the secondary owning files must stay populated."""
        self._check_owner("secondary_012")

    def test_empty_uploads(self):
        """Deleting the last upload still schedules the Photos deletion."""
        (self.target / "photo.jpg").write_bytes(b"photo")
        self.manifest = self.plan()["manifest"]
        with self.assertLogs(level="WARNING"):
            plan = self.plan()
        self.assertEqual(len(plan["delete_from_photos"]), 1)
        self.assertEqual(plan["manifest"]["files"], {})

    def test_missing_source(self):
        """An absent directory is never an empty inventory."""
        for name in self.manifest["sources"]:
            with self.subTest(name=name):
                folder = self.root / name
                folder.rmdir()
                with self.assertRaises(SynoPhotosError):
                    self.plan()
                folder.mkdir()
