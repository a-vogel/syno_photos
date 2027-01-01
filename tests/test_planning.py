"""Portable regression tests for synchronization preflight and planning."""

import logging
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from _syno_photos import inventory, planning
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode, RunStatus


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
        self.manifest = {"album": "Sample", "sources": sources, "files": {}}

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


def metadata(version):
    """Distinguish contents only by digest, keeping size and timestamp fixed."""
    return {"size": 1, "mtime_ns": 10, "sha256": version * 64}


def entry(owner, version):
    """Build the expected manifest record for one file."""
    return {"source_id": owner, **metadata(version)}


class SyncPlanningTests(unittest.TestCase):
    """Verify directions, ownership, warning codes and accounting per path."""

    path = "nested/image.jpg"

    def check_case(self, owner, case, tracked=True):
        """Start tracked files at version a and compare both current versions."""
        source, photo, action, winner, code = case
        files = {self.path: entry(owner, "a")} if tracked else {}
        sources = {owner: {self.path: metadata(source)} if source else {}}
        photos = {self.path: metadata(photo)} if photo else {}
        status = RunStatus()
        logging.root.addFilter(status)
        try:
            plan = planning.build_sync_plan(
                {"album": "Sample", "files": files}, sources, photos
            )
        finally:
            logging.root.removeFilter(status)

        self.assertEqual(status.code, code)
        self.assertEqual(status.warnings, int(code != 0))
        expected = {self.path: entry(owner, winner)} if winner else {}
        self.assertEqual(plan["manifest"]["files"], expected)
        self._check_operations(plan, action, photo, winner)

    def _check_operations(self, plan, action, photo, winner):
        for key in ("copy_to_photos", "copy_to_uploads", "delete_from_photos"):
            ops = plan[key]
            self.assertEqual(len(ops), int(key == action))
            if ops:
                self.assertEqual(ops[0]["relative_path"], self.path)
                if key == "delete_from_photos":
                    self.assertEqual(ops[0]["expected"], metadata(photo))
                else:
                    self.assertEqual(ops[0]["metadata"], metadata(winner))
        self.assertEqual(
            plan["unchanged"], [self.path] if action == "unchanged" else []
        )

    def test_source_edits(self):
        """Only overwriting a divergent Photos edit warrants code 17."""
        for owner in ("primary", "secondary_007"):
            for case in (
                ("a", "a", "unchanged", "a", 0),
                ("b", "a", "copy_to_photos", "b", 0),
                ("a", "b", "copy_to_photos", "a", 17),
                ("b", "c", "copy_to_photos", "b", 17),
                ("b", "b", "unchanged", "b", 0),
            ):
                with self.subTest(owner=owner, case=case):
                    self.check_case(owner, case)

    def test_upload_edits(self):
        """Photos wins divergent edits, while one-sided changes propagate quietly."""
        for case in (
            ("a", "a", "unchanged", "a", 0),
            ("b", "a", "copy_to_photos", "b", 0),
            ("a", "b", "copy_to_uploads", "b", 0),
            ("b", "c", "copy_to_uploads", "c", 17),
            ("b", "b", "unchanged", "b", 0),
        ):
            with self.subTest(case=case):
                self.check_case("upload", case)

    def test_removals(self):
        """Restore missing Photos files and preserve project-side deletion rules."""
        for owner in ("primary", "secondary_007", "upload"):
            for case in (
                ("a", None, "copy_to_photos", "a", 0),
                (None, "a", "delete_from_photos", None, 16),
                (None, "b", "delete_from_photos", None, 16),
                (None, None, None, None, 0),
            ):
                with self.subTest(owner=owner, case=case):
                    self.check_case(owner, case)

    def test_new_files(self):
        """Count matching new pairs once and assign Photos-only files to Uploads."""
        for owner in ("primary", "secondary_007", "upload"):
            for case in (
                ("b", None, "copy_to_photos", "b", 0),
                ("b", "b", "unchanged", "b", 0),
            ):
                with self.subTest(owner=owner, case=case):
                    self.check_case(owner, case, tracked=False)
        self.check_case("upload", (None, "b", "copy_to_uploads", "b", 0), tracked=False)

    def test_promotion(self):
        """Moving an upload to a source changes ownership without a copy."""
        manifest = {"files": {self.path: entry("upload", "a")}}
        current = {self.path: metadata("a")}
        plan = planning.build_sync_plan(manifest, {"primary": current}, current)
        self.assertEqual(plan["manifest"]["files"][self.path], entry("primary", "a"))
        self.assertEqual(plan["unchanged"], [self.path])

    def test_conflicts(self):
        """Reject conflicting new files, duplicate paths and source reassignment."""
        current = {self.path: metadata("a")}
        for files, sources, photos in (
            ({}, {"primary": current}, {self.path: metadata("b")}),
            ({}, {"primary": current, "upload": current}, {}),
            ({self.path: entry("primary", "a")}, {"secondary_007": current}, {}),
        ):
            with self.subTest(sources=sources), self.assertRaises(
                SynoPhotosError
            ) as err:
                planning.build_sync_plan(
                    {"album": "Sample", "files": files}, sources, photos
                )
            self.assertEqual(err.exception.code, ExitCode.ERROR_CONFLICT)
