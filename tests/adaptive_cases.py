"""Shared verification cases for local and native DSM transaction suites."""

import json
import os
import time
from dataclasses import replace
from unittest.mock import patch

from _syno_photos import inventory, settings, verification, workflows
from _syno_photos import verification_cache as cache
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode


class AdaptiveMixin:
    """Run real album workflows with a controlled verification clock."""

    def _adaptive(self):
        settings.current = replace(
            self.paths, verification=settings.Verification("adaptive", 1)
        )
        self.initialize()
        clock = patch.object(
            verification, "now_ns", return_value=time.time_ns() + 10_000_000_000
        )
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.record = self.paths.cache_dir / "album.json"

    def _sync(self, cached, operations=0, **kwargs):
        with self.assertLogs(level="INFO") as logs:
            self.assertEqual(workflows.synchronize_all(**kwargs), operations)
        self.assertIn(f"albums, {cached} cached,", " ".join(logs.output))
        return logs

    def test_cache_hit_and_interval(self):
        """Hits skip media reads and cannot postpone the next full check."""
        self._adaptive()
        self._sync(0)
        before = self.record.stat()
        start = self.clock.return_value
        self.clock.return_value += verification.HOUR_NS - 1
        with patch.object(inventory, "hash_media", side_effect=AssertionError("read")):
            self._sync(1)
        self.assertTrue(os.path.samestat(before, self.record.stat()))
        self.assertEqual(cache.load("album")["last_full_check_ns"], start)
        self.clock.return_value += 1
        self._sync(0)
        self.assertEqual(
            cache.load("album")["last_full_check_ns"], self.clock.return_value
        )
        self.clock.return_value -= 1
        self._sync(0)

    def test_force_and_preview(self):
        """Preview never creates, refreshes or invalidates cache entries."""
        self._adaptive()
        self._sync(0, dry_run=True)
        self.assertFalse(self.record.exists())
        self._sync(0)
        before = self.record.read_bytes()
        self.clock.return_value += 100
        self._sync(1, dry_run=True)
        with patch.object(inventory, "hash_media", wraps=inventory.hash_media) as read:
            self._sync(0, dry_run=True, full_check=True)
            self.assertEqual(read.call_count, 4)
        self.assertEqual(self.record.read_bytes(), before)
        self._sync(0, full_check=True)
        self.assertNotEqual(self.record.read_bytes(), before)
        self.original.unlink()
        self._sync(0, operations=1, dry_run=True)
        self.assertTrue(self.record.exists())
        self._sync(0, operations=1)
        self.assertFalse(self.record.exists())

    def test_source_edit(self):
        """Preserving size and mtime cannot hide a changed ctime."""
        self._adaptive()
        self._sync(0)
        stamp = self.original.stat().st_mtime_ns
        self.original.write_bytes(b"new")
        os.utime(self.original, ns=(stamp, stamp))
        with patch.object(
            workflows, "build_sync_journal", wraps=workflows.build_sync_journal
        ) as build:
            self._sync(0, operations=1)
            build.assert_called_once()
        self.assertEqual(self.photo.read_bytes(), b"new")
        self.assertFalse(self.record.exists())
        self._sync(0)
        self._sync(1)

    def test_upload_and_photos(self):
        """Detect a new upload and a subsequent edit on the Photos side."""
        self._adaptive()
        self._sync(0)
        photo = self.target / "added.jpg"
        photo.write_bytes(b"first")
        self._sync(0, operations=1)
        self._sync(0)
        self._sync(1)
        photo.write_bytes(b"second")
        self._sync(0, operations=1)
        self.assertEqual((self.upload / photo.name).read_bytes(), b"second")

    def test_manifest_only(self):
        """An identical new pair requires an update even with zero copies."""
        self._adaptive()
        self._sync(0)
        for folder in (self.source, self.target):
            (folder / "new.jpg").write_bytes(b"new")
        self._sync(0)
        self.assertFalse(self.record.exists())
        self._sync(0)
        self._sync(1)
        path = self.paths.manifest_dir / "album.json"
        data = json.loads(path.read_bytes())
        data["updated_at"] = "2026-01-01T12:00:00+00:00"
        path.write_text(json.dumps(data), encoding="utf-8")
        self._sync(0)

    def test_stability_guard(self):
        """Recent changes are not eligible for a reusable result."""
        self._adaptive()
        self.clock.return_value = (
            self.original.stat().st_ctime_ns + verification.GUARD_NS
        )
        self._sync(0)
        self.assertFalse(self.record.exists())
        self.clock.return_value = time.time_ns() + 10_000_000_000
        self._sync(0)
        self._sync(1)

    def test_cache_failure(self):
        """Corrupt data falls back to full reads and unsafe storage stops sync."""
        self._adaptive()
        self._sync(0)
        self.record.write_bytes(b"broken")
        logs = self._sync(0)
        self.assertIn(
            ExitCode.WARN_CACHE, [getattr(r, "exit_code", None) for r in logs.records]
        )
        self._sync(1)
        self.record.chmod(0o644)
        with self.assertRaises(SynoPhotosError) as error:
            workflows.synchronize_all()
        self.assertEqual(error.exception.code, ExitCode.ERROR_CACHE)

    def test_failed_preflight(self):
        """A failed mandatory check must leave the previous time in place."""
        self._adaptive()
        self._sync(0)
        before = self.record.read_bytes()
        self.clock.return_value += verification.HOUR_NS
        with patch.object(
            workflows.local, "preflight", side_effect=SynoPhotosError("abort")
        ):
            with self.assertRaises(SynoPhotosError):
                workflows.synchronize_all()
        self.assertEqual(before, self.record.read_bytes())
        self._sync(0)

    def test_mixed_albums(self):
        """One changed album is fully read without discarding the other hit."""
        self._adaptive()
        configs = self.paths.album_config_dir
        other = json.loads((configs / "album.json").read_bytes())
        other.update(name="Other", photos_target="Other")
        other["primary"]["project"] = "Other"
        (configs / "other.json").write_text(json.dumps(other), encoding="utf-8")
        (self.target.parent / "Other").mkdir()
        project = self.paths.project_root / "Other"
        for name in ("Output", "Uploads"):
            (project / name).mkdir(parents=True)
        workflows.initialize_album("other")
        self._sync(0)
        self._sync(2)
        before = self.record.read_bytes()
        (project / "Output" / "new.jpg").write_bytes(b"new")
        self._sync(1, operations=1)
        self.assertEqual(self.record.read_bytes(), before)
        self.assertFalse((self.paths.cache_dir / "other.json").exists())
        self._sync(1)
        self._sync(2)

    def test_recovery_bypasses_cache(self):
        """Recovery rehashes the inputs even if a snapshot exists."""
        self._adaptive()
        self._sync(0)
        stale = self.record.read_bytes()
        self.original.write_bytes(b"edited")
        with patch.object(
            workflows, "execute_sync_operations", side_effect=KeyboardInterrupt
        ):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        self.assertFalse(self.record.exists())
        self.record.write_bytes(stale)
        self.record.chmod(0o600)
        with patch.object(cache, "load", side_effect=AssertionError("cache used")):
            workflows.synchronize_all()
        self.assertEqual(self.photo.read_bytes(), b"edited")
        self.assertFalse(self.record.exists())

    def test_full_mode(self):
        """Switching back to full mode still retires stale records before writes."""
        self._adaptive()
        self._sync(0)
        settings.current = self.paths
        with patch.object(cache, "load", side_effect=AssertionError("cache used")):
            self._sync(0)
            self.original.write_bytes(b"edited")
            self._sync(0, operations=1)
        self.assertFalse(self.record.exists())

    def test_invalidation_failure(self):
        """A failure before staging must leave media untouched."""
        self._adaptive()
        self._sync(0)
        self.original.write_bytes(b"updated")
        with patch.object(cache, "invalidate", side_effect=SynoPhotosError("blocked")):
            with self.assertRaises(SynoPhotosError):
                workflows.synchronize_all()
        self.assertEqual(self.photo.read_bytes(), b"old")
        self.assertFalse(self.paths.journal_file.exists())

    def test_excluded_files_on_hit(self):
        """Exclusions and incomplete-copy diagnostics still apply on cache hits."""
        self._adaptive()
        self._sync(0)
        (self.source / "._item.jpg").write_bytes(b"metadata")
        (self.target / ".syno_photos_copy_partial.tmp").write_bytes(b"partial")
        logs = self._sync(1)
        self.assertIn(
            ExitCode.WARN_COPY_TEMP,
            [getattr(r, "exit_code", None) for r in logs.records],
        )

    def test_changed_during_preflight(self):
        """A stale plan for a cached album must not overwrite an edited manifest."""
        self._adaptive()
        self._sync(0)
        path = self.paths.manifest_dir / "album.json"
        data = json.loads(path.read_bytes())
        data["updated_at"] = "2026-01-01T12:00:00+00:00"

        def change(_operations):
            path.write_text(json.dumps(data), encoding="utf-8")

        with patch.object(workflows.local, "preflight", side_effect=change):
            with self.assertRaises(SynoPhotosError) as error:
                workflows.synchronize_all()
        self.assertEqual(error.exception.code, ExitCode.ERROR_MANIFEST)
