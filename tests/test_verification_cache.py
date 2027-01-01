"""Verification metadata, journal compatibility and disposable cache storage."""

import json
import os
import stat
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from _syno_photos import settings
from _syno_photos import verification_cache as cache
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode


class CacheTests(unittest.TestCase):
    """Use private temporary paths and emulate root ownership for local tests."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        template = Path(__file__).resolve().parents[1] / "syno_photos.json"
        self.data = json.loads(template.read_bytes())
        self.data.pop("verification", None)
        paths = replace(settings.parse_paths(self.data), run_dir=self.root)
        for mock in (
            patch.object(settings, "current", paths),
            patch.object(cache, "ROOT", (os.geteuid(), self.root.stat().st_gid)),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.file = paths.cache_dir / "album.json"
        self.state = cache.snapshot({}, {}, {"primary": {}, "upload": {}}, {})

    def test_settings(self):
        """Keep legacy checks and accept explicit adaptive mode."""
        self.assertEqual(settings.parse_paths(self.data).verification.mode, "full")
        self.data["verification"] = {"mode": "adaptive"}
        policy = settings.parse_paths(self.data).verification
        self.assertEqual(policy, settings.Verification("adaptive", 24))
        self.data["verification"]["full_check_interval_hours"] = 6
        self.assertEqual(
            settings.parse_paths(self.data).verification.full_check_interval_hours, 6
        )

    def test_invalid_settings(self):
        """Reject unknown options and invalid intervals at the config boundary."""
        path = self.root / "settings.json"
        path.touch(mode=0o600)
        invalid = [None, {}, [], "full", {"mode": "other"}, {"mode": "full", "new": 1}]
        invalid.extend(
            {"mode": "adaptive", "full_check_interval_hours": value}
            for value in (0, -1, True, 1.5, "12", None)
        )
        for value in invalid:
            with self.subTest(value=value):
                path.write_text(json.dumps(dict(self.data, verification=value)))
                with self.assertRaises(SynoPhotosError) as error:
                    settings.load(path)
                self.assertEqual(error.exception.code, ExitCode.ERROR_CONFIG)

    def test_reserved_directory(self):
        """Do not allow a log or manifest to be replaced by a cache record."""
        folder = settings.parse_paths(self.data).cache_dir
        for key in ("manifest_dir", "album_config_dir", "log_file"):
            with self.assertRaises(ValueError):
                settings.parse_paths(dict(self.data, **{key: str(folder / "item")}))

    def test_per_side(self):
        """Bind each side to paths and all five fields independently."""
        meta = {key: 1 for key in cache.METADATA}
        files = {"item": meta}
        sources = {"primary": files, "upload": {}}
        state = cache.snapshot({}, {}, sources, files)
        for key in ("size", "mtime_ns", "ctime_ns", "device", "inode"):
            photos = {"item": dict(meta, **{key: 2})}
            changed = cache.snapshot({}, {}, sources, photos)
            self.assertNotEqual(state["photos"], changed["photos"])
            self.assertEqual(state["sources"], changed["sources"])
        self.assertNotEqual(state, cache.snapshot({}, {}, sources, {"other": meta}))
        self.assertNotEqual(
            state, cache.snapshot({"target": self.root}, {}, sources, files)
        )
        self.assertNotEqual(state, cache.snapshot({}, {"version": 1}, sources, files))

    def test_round_trip(self):
        """Missing records need no setup. Writes replace one private file."""
        self.assertIsNone(cache.load("album"))
        cache.invalidate("album")
        self.assertFalse(self.file.parent.exists())
        cache.save("album", self.state, 10)
        self.assertEqual(stat.S_IMODE(self.file.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        old = self.file.stat().st_ino
        cache.save("album", self.state, 20)
        self.assertNotEqual(old, self.file.stat().st_ino)
        self.assertEqual(cache.load("album")["last_full_check_ns"], 20)
        self.assertEqual(cache.load("album")["snapshot"], self.state)
        cache.invalidate("album")
        self.assertFalse(self.file.exists())

    def test_corruption(self):
        """Malformed, altered and obsolete records cannot produce a hit."""
        cache.save("album", self.state, 10)
        data = json.loads(self.file.read_bytes())
        data["last_full_check_ns"] += 1
        for raw in ("{", "[]", '{"version":1,"version":2}', json.dumps(data)):
            self.file.write_text(raw)
            with self.assertLogs(level="WARNING") as logs:
                self.assertIsNone(cache.load("album"))
            self.assertEqual(logs.records[0].exit_code, ExitCode.WARN_CACHE)
        self.file.write_text('{"version":2}')
        with self.assertLogs(level="INFO") as logs:
            self.assertIsNone(cache.load("album"))
        self.assertEqual(logs.records[0].levelname, "INFO")

    def test_interrupted_write(self):
        """A failed replace leaves the last good record and no temp files."""
        cache.save("album", self.state, 10)
        with patch.object(os, "replace", side_effect=OSError("busy")), self.assertLogs(
            level="WARNING"
        ) as logs:
            cache.save("album", self.state, 20)
        self.assertEqual(logs.records[0].exit_code, ExitCode.WARN_CACHE)
        self.assertEqual(cache.load("album")["last_full_check_ns"], 10)
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])
        with patch.object(os, "unlink", side_effect=OSError("busy")):
            with self.assertRaises(SynoPhotosError) as error:
                cache.invalidate("album")
        self.assertEqual(error.exception.code, ExitCode.ERROR_CACHE)

    def assert_unsafe(self):
        """Unsafe objects cannot be read, overwritten or removed."""
        for function, args in (
            (cache.load, ()),
            (cache.save, (self.state, 10)),
            (cache.invalidate, ()),
        ):
            with self.assertRaises(SynoPhotosError) as error:
                function("album", *args)
            self.assertEqual(error.exception.code, ExitCode.ERROR_CACHE)

    def test_unsafe_files(self):
        """Reject file links, nonregular files and shared access."""
        cache.save("album", self.state, 10)
        other = self.root / "other"
        os.link(self.file, other)
        self.assert_unsafe()
        self.file.unlink()
        self.file.symlink_to(other)
        self.assert_unsafe()
        self.file.unlink()
        os.mkfifo(self.file, 0o600)
        self.assert_unsafe()
        self.file.unlink()
        self.file.touch(mode=0o644)
        self.file.chmod(0o644)
        self.assert_unsafe()

    def test_unsafe_directories(self):
        """Reject symlinks, wrong ownership, shared paths and traversal."""
        self.file.parent.symlink_to(self.root)
        self.assert_unsafe()
        self.file.parent.unlink()
        self.file.parent.mkdir()
        self.file.parent.chmod(0o755)
        self.assert_unsafe()
        self.file.parent.chmod(0o700)
        with patch.object(cache, "ROOT", (-1, -1)):
            self.assert_unsafe()
        with self.assertRaises(SynoPhotosError):
            cache.save("../other", self.state, 10)
