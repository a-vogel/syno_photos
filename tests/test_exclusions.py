"""Portable checks for ignored regular files and inventory safeguards."""

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from _syno_photos import inventory
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode


class ExclusionTests(unittest.TestCase):
    """Use private directories without DSM dependencies."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()

    def test_file_names(self):
        """Match only the documented patterns, including at nested levels."""
        folder = self.root / "folder.tmp"
        folder.mkdir()
        kept = (
            "photo.jpg",
            "photo.xmp",
            "photo.AAE",
            "photo.MOV",
            "photo.RAW",
            "photo.tmp.jpg",
            "report.partial",
            "myThumbs.db",
            "desktop.ini.bak",
            "foo._image",
            ".hidden",
        )
        for name in kept + (
            "._image.jpg",
            "._index",
            "Thumbs.db",
            "DESKTOP.Ini",
            "image.PaRt",
            "upload.tmp",
            "copy.TMP",
            ".DS_Store",
        ):
            (folder / name).write_bytes(b"content")
        self.assertEqual(
            set(inventory.inventory_directory(self.root)),
            {"folder.tmp/" + name for name in kept},
        )

    def test_temp_warning(self):
        """An interrupted internal copy still emits warning 12."""
        (self.root / ".syno_photos_copy_123.tmp").touch()
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(inventory.inventory_directory(self.root), {})
        self.assertEqual([r.exit_code for r in logs.records], [ExitCode.WARN_COPY_TEMP])

    def test_symlink(self):
        """A matching name cannot hide a symbolic link."""
        (self.root / "._link").symlink_to(self.root)
        with self.assertRaisesRegex(SynoPhotosError, "Symbolic link"):
            inventory.inventory_directory(self.root)

    def test_reserved_entry(self):
        """A temporary suffix cannot hide a reserved transaction name."""
        (self.root / ".syno_photos_delete_123.tmp").touch()
        with self.assertRaises(SynoPhotosError) as error:
            inventory.inventory_directory(self.root)
        self.assertEqual(error.exception.code, ExitCode.ERROR_QUARANTINE)

    def test_empty_source_guard(self):
        """Metadata cannot mask the disappearance of a tracked media file."""
        (self.root / "._image.jpg").touch()
        manifest = {
            "sources": {"primary": {"kind": "primary", "path": str(self.root)}},
            "files": {"image.jpg": {"source_id": "primary"}},
        }
        with self.assertRaisesRegex(SynoPhotosError, "Source directory is empty"):
            inventory.inventory_sync_sources(manifest)
