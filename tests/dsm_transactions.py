"""Opt-in transaction tests for DSM with native filesystem operations."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _syno_photos import (
    execution,
    filesystem,
    inventory,
    quarantine_management,
    settings,
    transaction_state,
    workflows,
)
from _syno_photos import local_quarantine as local
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode
from tests.adaptive_cases import AdaptiveMixin


class UnchangedMixin:
    """Exercise the boundary between unchanged and manifest-only syncs."""

    def test_skip_unchanged(self):
        """Check all media but leave the manifest and transaction storage alone."""
        self.initialize()
        manifest = self.paths.manifest_dir / "album.json"
        before = manifest.stat()
        with patch.object(workflows, "build_sync_journal") as build, patch.object(
            inventory, "inventory_directory", wraps=inventory.inventory_directory
        ) as scan, self.assertLogs(level="INFO") as logs:
            self.assertEqual(workflows.synchronize_all(), 0)
        build.assert_not_called()
        scan.assert_any_call(self.source)
        scan.assert_any_call(self.target)
        self.assertIn("Skipping transaction", " ".join(logs.output))
        self.assertEqual(manifest.stat().st_ino, before.st_ino)
        self.assertEqual(manifest.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertFalse(self.paths.journal_file.exists())

    def test_empty_unchanged(self):
        """An initialized album can also stay empty."""
        self.original.unlink()
        (self.source / "keep.jpg").unlink()
        workflows.initialize_album("album")
        with patch.object(workflows, "_run_sync_transaction") as run:
            self.assertEqual(workflows.synchronize_all(), 0)
        run.assert_not_called()

    def test_multiple_unchanged(self):
        """A change to just one album still commits the whole group."""
        self.initialize()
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
        with patch.object(
            workflows, "commit_sync_manifests", wraps=workflows.commit_sync_manifests
        ) as commit:
            self.assertEqual(workflows.synchronize_all(), 0)
            commit.assert_not_called()
            for folder in (self.source, self.target):
                (folder / "pair.jpg").write_bytes(b"identical")
            self.assertEqual(workflows.synchronize_all(), 0)
            commit.assert_called_once()
            self.assertEqual(len(commit.call_args[0][0]), 2)
        manifest = self.paths.manifest_dir / "album.json"
        self.assertIn("pair.jpg", json.loads(manifest.read_bytes())["files"])

    def test_manifest_changed_after_scan(self):
        """A concurrent manifest edit must not be reported as an unchanged run."""
        self.initialize()
        manifest = self.paths.manifest_dir / "album.json"
        changed = json.loads(manifest.read_bytes())
        changed["updated_at"] = "2026-01-01T00:00:00+00:00"

        def edit_manifest(_operations):
            manifest.write_text(json.dumps(changed), encoding="utf-8")

        with patch.object(local, "preflight", side_effect=edit_manifest):
            with self.assertRaisesRegex(SynoPhotosError, "Manifest changed") as error:
                workflows.synchronize_all()
        self.assertEqual(error.exception.code, ExitCode.ERROR_MANIFEST)
        self.assertFalse(self.paths.journal_file.exists())
        self.assertEqual(json.loads(manifest.read_bytes()), changed)

    def test_timestamp_only(self):
        """A new source timestamp needs a manifest commit without a copy."""
        self.initialize()
        stamp = self.original.stat().st_mtime_ns + 2_000_000_000
        os.utime(self.original, ns=(stamp, stamp))
        with patch.object(
            workflows,
            "execute_sync_operations",
            wraps=workflows.execute_sync_operations,
        ) as execute:
            self.assertEqual(workflows.synchronize_all(), 0)
            execute.assert_called_once()
            self.assertEqual(execute.call_args[0][0], [])
        manifest = self.paths.manifest_dir / "album.json"
        entry = json.loads(manifest.read_bytes())["files"][self.original.name]
        self.assertEqual(entry["mtime_ns"], self.original.stat().st_mtime_ns)

    def test_unchanged_warning(self):
        """Skipping the transaction preserves warnings from the full scan."""
        self.initialize()
        (self.target / ".syno_photos_copy_partial.tmp").write_bytes(b"partial")
        with self.assertLogs(level="INFO") as logs:
            self.assertEqual(workflows.synchronize_all(), 0)
        self.assertIn("Skipping transaction", " ".join(logs.output))
        self.assertIn(
            ExitCode.WARN_COPY_TEMP,
            [getattr(record, "exit_code", None) for record in logs.records],
        )


class WorkflowCases:  # pylint: disable=no-member,too-many-instance-attributes
    """Same transaction scenarios with native DSM or emulated system calls."""

    def _make_tree(
        self, volume, roots
    ):  # pylint: disable=attribute-defined-outside-init
        """Use only fresh private subdirectories of the three allowed roots."""

        def fresh(root):
            if root.resolve(strict=True) != root:
                raise RuntimeError(f"Unexpected test root: {root}")
            # pylint: disable-next=consider-using-with
            temp = tempfile.TemporaryDirectory(
                prefix="syno-photos-transaction-test-", dir=root
            )
            self.addCleanup(temp.cleanup)
            return Path(temp.name)

        admin, photos, projects = map(fresh, roots)
        paths = settings.Paths(
            volume,
            projects,
            photos,
            admin / "albums",
            admin / "manifests",
            admin / "run",
            admin / "log",
        )
        self.paths = paths
        self.enter_patch(patch.object(settings, "current", paths))
        self.target = photos / "Album"
        self.source = projects / "Project" / "Output"
        self.upload = projects / "Project" / "Uploads"
        for folder in (
            paths.album_config_dir,
            paths.manifest_dir,
            paths.run_dir,
            self.target,
            self.source,
            self.upload,
        ):
            folder.mkdir(mode=0o700, parents=True)
        album = {
            "version": 1,
            "name": "Album",
            "photos_target": "Album",
            "primary": {
                "project": "Project",
                "source_folder": "Output",
                "upload_folder": "Uploads",
            },
        }
        (paths.album_config_dir / "album.json").write_text(
            json.dumps(album), encoding="utf-8"
        )
        self.original = self.source / "item.jpg"
        self.photo = self.target / "item.jpg"
        self.original.write_bytes(b"old")
        (self.source / "keep.jpg").write_bytes(b"keep")
        self.private = photos / local.NAME
        # Simulate one-time administrative provisioning only in fresh test trees.
        for folder in (self.private, projects / local.NAME):
            folder.mkdir(mode=0o700)
            folder.chmod(0o700)

    def enter_patch(self, mock):
        """Restore every patched function after each scenario."""
        mock.start()
        self.addCleanup(mock.stop)

    def journal(self):
        """Read the durable journal after an interruption."""
        return json.loads(self.paths.journal_file.read_bytes())

    def initialize(self):
        """Create a known initial manifest and media file."""
        workflows.initialize_album("album")
        self.assertEqual(self.photo.read_bytes(), b"old")
        self.assertFalse(self.paths.journal_file.exists())

    def test_missing_quarantine(self):
        """A missing administrator-provisioned root must stay missing."""
        self.private.rmdir()
        for dry_run in (True, False):
            with self.assertRaises(SynoPhotosError) as error:
                workflows.initialize_album("album", dry_run=dry_run)
            self.assertEqual(error.exception.code, ExitCode.ERROR_QUARANTINE)
            self.assertFalse(self.private.exists())
            self.assertFalse(self.paths.journal_file.exists())
            self.assertFalse(self.photo.exists())

    def test_metadata_exclusions(self):
        """Retire old metadata entries without removing or restoring any files."""
        self.original.unlink()
        (self.source / "keep.jpg").unlink()
        sidecar = self.source / "._media.jpg"
        sidecar.write_bytes(b"resource")
        upload = self.target / "desktop.ini"
        upload.write_bytes(b"settings")
        # Simulate initialization before these exclusions existed.
        with patch.object(inventory, "is_excluded_file", return_value=False):
            workflows.initialize_album("album")
        manifest = self.paths.manifest_dir / "album.json"
        before = manifest.read_bytes()
        self.assertEqual(set(json.loads(before)["files"]), {sidecar.name, upload.name})
        sidecar.unlink()
        (self.upload / upload.name).unlink()
        (self.target / "new.tmp").write_bytes(b"temporary")
        (self.source / "download.PART").write_bytes(b"incomplete")
        (self.upload / "Thumbs.db").write_bytes(b"cache")
        self.assertEqual(workflows.synchronize_all(dry_run=True), 0)
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual(workflows.synchronize_all(), 0)
        self.assertEqual(json.loads(manifest.read_bytes())["files"], {})
        self.assertEqual((self.target / sidecar.name).read_bytes(), b"resource")
        self.assertEqual(upload.read_bytes(), b"settings")
        self.assertFalse(sidecar.exists())
        self.assertFalse((self.upload / upload.name).exists())
        self.assertFalse((self.upload / "new.tmp").exists())
        self.assertFalse((self.target / "download.PART").exists())
        self.assertFalse((self.target / "Thumbs.db").exists())
        self.assertFalse(self.paths.journal_file.exists())

    def test_round_trip(self):
        """Run init, upload, replacement in both directions, deletion and no-op."""
        workflows.initialize_album("album", dry_run=True)
        self.assertEqual(list(self.private.iterdir()), [])
        self.initialize()
        extra = self.target / "extra.jpg"
        extra.write_bytes(b"upload")
        workflows.synchronize_all()
        upload = self.upload / extra.name
        self.assertEqual(upload.read_bytes(), b"upload")
        self.original.write_bytes(b"new")
        extra.write_bytes(b"updated")
        workflows.synchronize_all(dry_run=True)
        self.assertEqual(self.photo.read_bytes(), b"old")
        workflows.synchronize_all()
        self.assertEqual(self.photo.read_bytes(), b"new")
        self.assertEqual(upload.read_bytes(), b"updated")
        self.original.unlink()
        workflows.synchronize_all()
        self.assertFalse(self.photo.exists())
        self.assertEqual(workflows.synchronize_all(), 0)
        for root in (self.private, self.paths.project_root / local.NAME):
            self.assertEqual(list(root.iterdir()), [])

    def test_cleanup_only(self):
        """Do not plan new work when retrying committed cleanup."""
        self.initialize()
        self.original.unlink()
        with patch.object(
            transaction_state, "cleanup_delete_quarantines", side_effect=OSError("busy")
        ):
            with self.assertRaises(SynoPhotosError) as error:
                workflows.synchronize_all()
        self.assertEqual(error.exception.code, ExitCode.ERROR_CLEANUP)
        self.assertEqual(self.journal()["state"], "cleaning_up")
        self.original.write_bytes(b"later")
        with self.assertRaises(SynoPhotosError):
            workflows.synchronize_all(dry_run=True)
        workflows.synchronize_all()
        self.assertFalse(self.photo.exists())
        self.assertFalse(self.paths.journal_file.exists())
        self.assertEqual(list(self.private.iterdir()), [])

    def test_init_cleanup(self):
        """An interrupted cleanup never rolls back initialization."""
        with patch.object(
            transaction_state,
            "cleanup_delete_quarantines",
            side_effect=KeyboardInterrupt,
        ):
            with self.assertRaises(KeyboardInterrupt):
                workflows.initialize_album("album")
        self.assertEqual(self.journal()["state"], "cleaning_up")
        self.initialize()

    def test_rollback(self):
        """Restore the exact old inode after a replacement and failed commit."""
        self.initialize()
        before = self.photo.stat()
        self.original.write_bytes(b"changed")
        with patch.object(
            workflows, "commit_sync_manifests", side_effect=OSError("stop")
        ):
            with self.assertRaises(SynoPhotosError):
                workflows.synchronize_all()
        self.assertEqual(self.journal()["state"], "rolled_back")
        self.assertTrue(os.path.samestat(before, self.photo.stat()))
        self.assertEqual(self.photo.read_bytes(), b"old")

    def test_after_rename(self):
        """Resume a replacement interrupted between the two renames."""
        self.initialize()
        self.original.write_bytes(b"changed")
        original = filesystem.move_durable

        def interrupt(*args):
            original(*args)
            raise KeyboardInterrupt

        with patch.object(filesystem, "move_durable", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        self.assertFalse(self.photo.exists())
        workflows.synchronize_all()
        self.assertEqual(self.photo.read_bytes(), b"changed")

    def test_temp(self):
        """Restart with a durable identity and a partially written temp."""
        self.initialize()
        self.original.write_bytes(b"changed")
        original = execution.write_sync_journal

        def interrupt(data):
            original(data)
            if data["operations"][0]["state"] == "install_prepared":
                raise KeyboardInterrupt

        with patch.object(execution, "write_sync_journal", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        self.assertTrue(list(self.target.glob("*.tmp")))
        workflows.synchronize_all()
        self.assertFalse(list(self.target.glob("*.tmp")))
        self.assertEqual(self.photo.read_bytes(), b"changed")

    def test_before_cleanup(self):
        """A committed journal must never be rolled back on changed inputs."""
        self.initialize()
        self.original.write_bytes(b"new")
        with patch.object(
            workflows, "finish_transaction", side_effect=KeyboardInterrupt
        ):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        self.assertEqual(self.journal()["state"], "committing")
        self.original.write_bytes(b"later")
        workflows.synchronize_all()
        self.assertEqual(self.photo.read_bytes(), b"new")
        self.assertFalse(self.paths.journal_file.exists())

    def test_resume_undo(self):
        """Recover after moving the installed replacement out of the way."""
        self.initialize()
        before = self.photo.stat()
        self.original.write_bytes(b"changed")
        with patch.object(
            workflows, "commit_sync_manifests", side_effect=OSError("stop")
        ), patch.object(
            transaction_state, "_discard_undo", side_effect=KeyboardInterrupt
        ):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        self.assertEqual(self.journal()["state"], "rolling_back")
        workflows.synchronize_all()
        self.assertTrue(os.path.samestat(before, self.photo.stat()))
        self.assertFalse(self.paths.journal_file.exists())

    def test_reserved_name(self):
        """Neither recover nor synchronize reserved entries inside media trees."""
        self.initialize()
        for root, name in (
            (self.target, local.NAME),
            (self.target, ".syno_photos_quarantine_old"),
            (self.source, ".syno_photos_delete_old"),
            (self.upload, ".syno_photos_replace_old"),
        ):
            with self.subTest(name=name):
                nested = root / "nested"
                nested.mkdir(exist_ok=True)
                entry = nested / name
                if root == self.target:
                    entry.mkdir()
                    payload = entry / "payload"
                else:
                    payload = entry
                payload.write_bytes(b"keep")
                for preview in (True, False):
                    with self.assertRaises(SynoPhotosError) as error:
                        workflows.synchronize_all(dry_run=preview)
                    self.assertEqual(error.exception.code, ExitCode.ERROR_QUARANTINE)
                    self.assertIn(name, str(error.exception))
                    self.assertEqual(payload.read_bytes(), b"keep")
                    self.assertFalse(self.paths.journal_file.exists())
                payload.unlink()
                if entry.is_dir():
                    entry.rmdir()

    def test_upload_resume(self):
        """An installed upload is a transaction output during recovery."""
        self.initialize()
        extra = self.target / "extra.jpg"
        extra.write_bytes(b"added")
        with patch.object(
            workflows, "commit_sync_manifests", side_effect=KeyboardInterrupt
        ):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        installed = self.upload / extra.name
        before = installed.stat()
        workflows.synchronize_all()
        self.assertTrue(os.path.samestat(before, installed.stat()))
        self.assertFalse(self.paths.journal_file.exists())

    def test_missing_original(self):
        """An absent original before unlink intent must not pass cleanup."""
        self.initialize()
        self.original.unlink()
        with patch.object(
            transaction_state,
            "cleanup_delete_quarantines",
            side_effect=KeyboardInterrupt,
        ):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        journal = self.journal()
        old = (
            self.private
            / journal["transaction_id"]
            / journal["operations"][0]["delete_quarantine_name"]
        )
        old.unlink()
        with self.assertRaises(SynoPhotosError):
            workflows.synchronize_all()
        self.assertEqual(self.journal()["state"], "cleaning_up")

    def test_changed_original(self):
        """An in-place change under the expected inode must survive."""
        self.initialize()
        self.original.unlink()
        with patch.object(
            transaction_state,
            "cleanup_delete_quarantines",
            side_effect=KeyboardInterrupt,
        ):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        journal = self.journal()
        old = (
            self.private
            / journal["transaction_id"]
            / journal["operations"][0]["delete_quarantine_name"]
        )
        old.write_bytes(b"changed")
        with self.assertRaises(SynoPhotosError):
            workflows.synchronize_all()
        self.assertEqual(old.read_bytes(), b"changed")

    def test_unlink_retry(self):
        """Interrupt after unlink but before recording completion."""
        self.initialize()
        self.original.unlink()
        original = quarantine_management.write_sync_journal

        def interrupt(data):
            if data["operations"][0].get("cleanup") == "done":
                raise KeyboardInterrupt
            original(data)

        with patch.object(
            quarantine_management, "write_sync_journal", side_effect=interrupt
        ):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        self.assertEqual(self.journal()["operations"][0]["cleanup"], "removing")
        workflows.synchronize_all()
        self.assertFalse(self.paths.journal_file.exists())

    def test_directory_retry(self):
        """An interrupted rmdir with durable intent is safe to repeat."""
        self.initialize()
        self.original.unlink()
        original = local.cleanup_directories

        def interrupt(data):
            original(data)
            raise KeyboardInterrupt

        with patch.object(local, "cleanup_directories", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        workflows.synchronize_all()
        self.assertFalse(self.paths.journal_file.exists())

    def test_foreign_file(self):
        """Unknown entries prevent rmdir and remain untouched."""
        self.initialize()
        self.original.unlink()
        with patch.object(local, "cleanup_directories", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                workflows.synchronize_all()
        unknown = self.private / self.journal()["transaction_id"] / "unrelated"
        unknown.write_bytes(b"keep")
        with self.assertRaises(SynoPhotosError):
            workflows.synchronize_all()
        self.assertEqual(unknown.read_bytes(), b"keep")
        unknown.unlink()
        workflows.synchronize_all()
        self.assertFalse(self.paths.journal_file.exists())


class NativeDSM(AdaptiveMixin, UnchangedMixin, WorkflowCases, unittest.TestCase):
    """Run only on the two designated test shares and private test tree."""

    def setUp(self):
        volume = Path("/volume1")
        roots = [
            volume / name
            for name in ("custom/test", "SynoPhotosTestA", "SynoPhotosTestB")
        ]
        if (
            os.geteuid() != 0
            or not Path(__file__).resolve().parents[1].parent == roots[0]
        ):
            raise RuntimeError("Run as root from /volume1/custom/test/<test-build>.")
        if len({root.stat().st_dev for root in roots}) != 3:
            raise RuntimeError("Expected three different subvolumes.")
        self._make_tree(volume, roots)
        filesystem.validate_data_volume(self.target, self.source, self.paths.run_dir)

    def test_inherited_acl(self):
        """Reject a quarantine directory with inherited DSM ACLs."""
        self.private.rmdir()
        self.private.mkdir(mode=0o700)
        with self.assertRaises(SynoPhotosError) as error:
            workflows.initialize_album("album")
        self.assertEqual(error.exception.code, ExitCode.ERROR_QUARANTINE)
        self.assertFalse(self.photo.exists())

    def test_permissions(self):
        """Deny a group-readable quarantine before any album changes."""
        self.initialize()
        self.private.chmod(0o750)
        self.original.write_bytes(b"changed")
        with self.assertRaises(SynoPhotosError) as error:
            workflows.synchronize_all()
        self.assertEqual(error.exception.code, ExitCode.ERROR_QUARANTINE)
        self.assertEqual(self.photo.read_bytes(), b"old")

    def test_cross_boundary(self):
        """Reject a real cross-subvolume pair before any rename."""
        source = filesystem.open_directory_nofollow(self.source)
        self.addCleanup(os.close, source)
        target = filesystem.open_directory_nofollow(self.target)
        self.addCleanup(os.close, target)
        with self.assertRaises(SynoPhotosError):
            filesystem.check_boundary(source, target)


if __name__ == "__main__":
    unittest.main(verbosity=2)
