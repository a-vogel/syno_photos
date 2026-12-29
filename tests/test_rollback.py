"""Rollback tests with real temporary manifests, files and durable journals."""

import hashlib
import json
import os
import shlex
import stat
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from _syno_photos import filesystem, journal_store, settings, workflows
from _syno_photos import transaction_state as tx
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode


def digest(data):
    """Return a journal-compatible hash of the exact file bytes."""
    return hashlib.sha256(data).hexdigest()


class RollbackFixture(unittest.TestCase):
    """Exercise interrupted rollback without touching installed NAS paths."""

    OLD = b'{ "old": true }\n'
    NEW = b'{"new": true}\n'

    def setUp(self):
        directory = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        template = Path(__file__).resolve().parents[1] / "syno_photos.json"
        local = root / "settings.json"
        local.write_bytes(template.read_bytes())
        local.chmod(0o600)
        paths = replace(
            settings.load(local), run_dir=root / "run", manifest_dir=root / "manifests"
        )
        paths.run_dir.mkdir(mode=0o700)
        paths.manifest_dir.mkdir(mode=0o700)
        self.start_patch(patch.object(settings, "current", paths))
        self.journal_file = paths.journal_file
        self.manifest = paths.manifest_dir / "album.json"
        self.transaction = paths.run_dir / "syno_photos_tx_abc"
        self.transaction.mkdir(mode=0o700)
        self.backup = self.transaction / "album.manifest"
        self.config = {
            "config_path": root / "album.json",
            "target": root,
            "sources": [{"upload": root}],
        }
        self.backup.write_bytes(self.OLD)
        self.manifest.write_bytes(self.NEW)
        self.manifest.chmod(0o600)
        self.album = {
            "album_id": "album",
            "manifest_path": str(self.manifest),
            "backup_path": str(self.backup),
            "old_manifest_hash": digest(self.OLD),
            "new_manifest_hash": digest(self.NEW),
            "new_manifest": {"new": True},
            "manifest_state": "committed",
        }
        self.journal = {
            "format_version": 2,
            "transaction_id": "abc",
            "transaction_dir": str(self.transaction),
            "state": "rolling_back",
            "albums": [self.album],
            "operations": [],
        }
        if os.geteuid() != 0:
            # The root-only checks run unmodified when the suite runs as root on DSM.
            self.start_patch(patch.object(journal_store, "validate_journal_directory"))
            self.start_patch(patch.object(tx, "validate_manifest_storage"))
            self.start_patch(patch.object(tx, "cleanup_delete_quarantines"))
            self.start_patch(
                patch.object(
                    workflows, "load_sync_journal", side_effect=self.read_journal
                )
            )
        self.start_patch(
            patch.object(
                workflows, "discover_configs", return_value=[self.config["config_path"]]
            )
        )
        self.start_patch(
            patch.object(workflows, "load_config", return_value=self.config)
        )

    def start_patch(self, patcher):
        """Undo test patches even when setup or an assertion fails."""
        patcher.start()
        self.addCleanup(patcher.stop)

    def read_journal(self):
        """Read a fresh copy from disk after a simulated process exit."""
        return json.loads(self.journal_file.read_bytes())

    def assert_incomplete(self):
        """Require a durable, retryable rollback after any failure."""
        with self.assertRaises(SynoPhotosError) as error:
            tx.rollback_sync_journal(self.journal)
        self.assertEqual(error.exception.code, ExitCode.ERROR_ROLLBACK)
        self.assertEqual(self.read_journal()["state"], "rolling_back")
        self.assertTrue(self.transaction.is_dir())


class ManifestRollbackTests(RollbackFixture):
    """Check atomic, byte-preserving restoration and validation."""

    def test_exact_restore_without_reflink(self):
        """Copy original bytes locally at the destination and preserve private mode."""
        with patch.object(
            tx, "copy_file_atomic", side_effect=AssertionError("reflink")
        ):
            tx.rollback_sync_journal(self.journal)
        self.assertEqual(self.manifest.read_bytes(), self.OLD)
        self.assertEqual(stat.S_IMODE(self.manifest.stat().st_mode), 0o600)
        self.assertEqual(self.read_journal()["state"], "rolled_back")
        self.assertEqual(list(self.manifest.parent.iterdir()), [self.manifest])

    def test_backup_creation_and_restore(self):
        """Use the same backup creation code as a regular synchronization."""
        self.backup.unlink()
        self.manifest.write_bytes(self.OLD)
        prepared = [{"config": self.config, "plan": {"manifest": {"new": True}}}]
        self.transaction.rmdir()
        tx.stage_transaction_backups(prepared, [], self.journal)
        self.assertEqual(self.backup.read_bytes(), self.OLD)
        self.manifest.write_bytes(self.NEW)
        self.journal["state"] = "committing"
        tx.rollback_sync_journal(self.journal)
        self.assertEqual(self.manifest.read_bytes(), self.OLD)

    def test_missing_manifest(self):
        """A missing destination can be recreated from a verified backup."""
        self.manifest.unlink()
        tx.rollback_sync_journal(self.journal)
        self.assertEqual(self.manifest.read_bytes(), self.OLD)

    def test_missing_or_damaged_backup(self):
        """Do not overwrite a manifest with incomplete backup data."""
        self.backup.unlink()
        self.assert_incomplete()
        self.backup.write_bytes(b"damaged")
        self.assert_incomplete()
        self.assertEqual(self.manifest.read_bytes(), self.NEW)

    def test_unrelated_manifest(self):
        """Leave changes outside the transaction alone."""
        self.manifest.write_bytes(b"unrelated")
        self.assert_incomplete()
        self.assertEqual(self.manifest.read_bytes(), b"unrelated")

    def test_interrupted_copy(self):
        """A failed ordinary copy leaves the old backup and current file intact."""
        with patch.object(tx.shutil, "copyfileobj", side_effect=OSError("disk full")):
            self.assert_incomplete()
        self.assertEqual(self.manifest.read_bytes(), self.NEW)
        self.assertEqual(self.backup.read_bytes(), self.OLD)
        self.assertEqual(list(self.manifest.parent.iterdir()), [self.manifest])

    def test_corrupt_staged_copy(self):
        """Detect a short copy before replacing the current manifest."""
        with patch.object(tx.shutil, "copyfileobj"):
            self.assert_incomplete()
        self.assertEqual(self.manifest.read_bytes(), self.NEW)

    def test_already_restored(self):
        """Restart after replace and before the journal update."""
        self.manifest.write_bytes(self.OLD)
        self.backup.unlink()
        tx.rollback_sync_journal(self.journal)
        self.assertEqual(
            self.read_journal()["albums"][0]["manifest_state"], "rolled_back"
        )

    def test_final_verification(self):
        """Never trust a completed entry after a later file change."""
        self.album["manifest_state"] = "rolled_back"
        self.assert_incomplete()
        self.assertEqual(self.manifest.read_bytes(), self.NEW)

    def test_late_change_before_cleanup(self):
        """Recheck the original state before discarding quarantine data."""
        original = tx.write_sync_journal

        def change_after_restore(data):
            original(data)
            if data["albums"][0]["manifest_state"] == "rolled_back":
                self.manifest.write_bytes(b"later change")

        with patch.object(tx, "write_sync_journal", side_effect=change_after_restore):
            self.assert_incomplete()
        self.assertTrue(self.backup.exists())

    def test_changed_file(self):
        """A changed destination must survive even if the journal says rolled back."""
        self.journal["operations"] = [
            {
                "state": "rolled_back",
                "destination_root": str(self.manifest.parent),
                "relative_path": self.manifest.name,
                "expected_destination": None,
            }
        ]
        self.assert_incomplete()
        self.assertEqual(self.manifest.read_bytes(), self.NEW)


class InterruptedRollbackTests(RollbackFixture):
    """Check durable state transitions and recovery dispatch."""

    def test_resume_sync_after_crash(self):
        """Resume from disk when interrupted after replace, before recording it."""
        with patch.object(tx, "_fsync_directory", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                tx.rollback_sync_journal(self.journal)
        self.assertEqual(self.read_journal()["state"], "rolling_back")
        self.assertEqual(self.manifest.read_bytes(), self.OLD)
        with patch.object(
            workflows, "validate_all_configs", side_effect=AssertionError("re-plan")
        ):
            self.assertEqual(workflows.synchronize_all(), 0)
        self.assertFalse(self.journal_file.exists())
        self.assertFalse(self.transaction.exists())

    def test_resume_init(self):
        """Remove only the manifest created by this interrupted initialization."""
        self.backup.unlink()
        self.album.update(old_manifest_hash=None, backup_path=None)
        self.journal.update(workflow="initialize", initialization_album_id="album")
        journal_store.write_sync_journal(self.journal)
        with patch.object(
            workflows, "inventory_initial_state", side_effect=AssertionError("init")
        ):
            workflows.initialize_album("album")
        self.assertFalse(self.manifest.exists())
        self.assertFalse(self.journal_file.exists())

    def test_dry_run(self):
        """Leave all recovery state untouched on a dry run."""
        journal_store.write_sync_journal(self.journal)
        before = self.journal_file.read_bytes()
        with self.assertRaises(SynoPhotosError) as error:
            workflows.synchronize_all(dry_run=True)
        self.assertEqual(error.exception.code, ExitCode.ERROR_RECOVERY)
        self.assertEqual(self.journal_file.read_bytes(), before)
        self.assertEqual(self.manifest.read_bytes(), self.NEW)

    def test_interrupted_staging(self):
        """Incomplete preparation must never start new file operations."""
        self.journal["state"] = "prepared"
        self.album.update(manifest_state="pending", backup_path=None)
        self.manifest.write_bytes(self.OLD)
        self.backup.unlink()
        journal_store.write_sync_journal(self.journal)
        self.assertEqual(workflows.synchronize_all(), 0)
        self.assertEqual(self.manifest.read_bytes(), self.OLD)
        self.assertFalse(self.journal_file.exists())

    def test_relocated_manifest(self):
        """Reject a changed manifest root before resuming any writes."""
        self.album["manifest_path"] = str(self.backup)
        journal_store.write_sync_journal(self.journal)
        with self.assertRaises(SynoPhotosError) as error:
            workflows.synchronize_all()
        self.assertEqual(error.exception.code, ExitCode.ERROR_ROLLBACK)
        self.assertTrue(self.backup.exists())
        self.assertTrue(self.journal_file.exists())

    def test_interrupted_file_rollback(self):
        """Retry a file removal interrupted before its status was saved."""
        root = self.config["target"]
        self.config["target"] = root / "Album"
        self.config["target"].mkdir()
        self.start_patch(
            patch.object(
                settings, "current", replace(settings.current, photos_root=root)
            )
        )
        self.start_patch(patch.object(tx.local, "_protect"))
        self.start_patch(patch.object(filesystem, "_mount", return_value=1))

        def rename(source, name, target, new):
            os.rename(name, new, src_dir_fd=source, dst_dir_fd=target)

        self.start_patch(
            patch.object(filesystem, "rename_noreplace_at", side_effect=rename)
        )
        photo = self.config["target"] / "test.jpg"
        photo.write_bytes(b"temporary")
        info = photo.stat()
        self.journal["operations"] = [
            {
                "state": "committed",
                "action": "copy_to_photos",
                "operation_id": "op_00000000",
                "copy_temp_name": ".syno_photos_copy_abc_0.tmp",
                "album_id": "album",
                "destination_root": str(photo.parent),
                "relative_path": photo.name,
                "installed_identity": [info.st_dev, info.st_ino],
                "expected_source": {
                    "sha256": digest(b"temporary"),
                    "mtime_ns": info.st_mtime_ns,
                    "size": info.st_size,
                },
                "expected_destination": None,
            }
        ]
        (root / tx.local.NAME).mkdir(mode=0o700)
        tx.local.prepare(self.journal)
        original = tx.write_sync_journal

        def interrupt(data):
            if data["operations"][0]["state"] == "rolled_back":
                raise KeyboardInterrupt
            original(data)

        with patch.object(tx, "write_sync_journal", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                tx.rollback_sync_journal(self.journal)
        self.assertFalse(photo.exists())
        self.assertEqual(self.read_journal()["operations"][0]["state"], "rolling_back")
        workflows.synchronize_all()
        self.assertFalse(photo.exists())
        self.assertEqual(self.manifest.read_bytes(), self.OLD)

    def test_unavailable_file_backup(self):
        """Require complete old file metadata before restoring a missing file."""
        self.journal["operations"] = [
            {
                "state": "committed",
                "destination_root": str(self.config["target"]),
                "relative_path": "lost.jpg",
                "expected_source": None,
                "expected_destination": {
                    "sha256": digest(b"old"),
                    "size": 3,
                    "mtime_ns": 1,
                },
            }
        ]
        self.assert_incomplete()

    def test_failed_cleanup_retry(self):
        """Preserve verified recovery state until cleanup succeeds."""
        with patch.object(
            tx, "cleanup_delete_quarantines", side_effect=OSError("busy")
        ):
            self.assert_incomplete()
        self.assertTrue(self.backup.exists())
        self.assertEqual(self.manifest.read_bytes(), self.OLD)
        workflows.synchronize_all()
        self.assertFalse(self.transaction.exists())

    def test_recovery_command_quoting(self):
        """The recovery hint must pass the original ID as one shell argument."""
        identifier = "Summer of '69"
        self.journal.update(workflow="initialize", initialization_album_id=identifier)
        journal_store.write_sync_journal(self.journal)
        with self.assertRaises(SynoPhotosError) as error:
            workflows.synchronize_all()
        self.assertEqual(error.exception.code, ExitCode.ERROR_JOURNAL)
        command = str(error.exception).split("resumed with ", 1)[1]
        self.assertEqual(shlex.split(command), ["init", "--album", identifier])

    def test_missing_recovery_id(self):
        """Do not suggest a shell command with an unusable placeholder."""
        self.journal.update(workflow="initialize", initialization_album_id=None)
        journal_store.write_sync_journal(self.journal)
        with self.assertRaises(SynoPhotosError) as error:
            workflows.synchronize_all()
        self.assertEqual(error.exception.code, ExitCode.ERROR_JOURNAL)
        self.assertNotIn("--album", str(error.exception))

    def test_partial_init_dry_run(self):
        """Never resume or apply a different album's transaction."""
        self.journal.update(workflow="initialize", initialization_album_id="album")
        journal_store.write_sync_journal(self.journal)
        with self.assertRaises(SynoPhotosError) as error:
            workflows.initialize_album("album", dry_run=True)
        self.assertEqual(error.exception.code, ExitCode.ERROR_RECOVERY)
        with self.assertRaises(SynoPhotosError):
            workflows.synchronize_all()
        self.assertEqual(self.manifest.read_bytes(), self.NEW)
        self.assertEqual(self.read_journal()["state"], "rolling_back")

    def test_no_forward_resume(self):
        """The generic forward recovery entry point rejects rollback journals."""
        with self.assertRaises(SynoPhotosError):
            tx.resume_sync_journal(self.journal, [])
        self.assertEqual(self.manifest.read_bytes(), self.NEW)
