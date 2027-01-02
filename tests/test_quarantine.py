"""Portable workflow coverage with real files and simulated DSM system calls."""

import errno
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _syno_photos import (
    config,
    execution,
    filesystem,
    inventory,
    journal_store,
    manifests,
    transaction_state,
    verification_cache,
    workflows,
)
from _syno_photos import local_quarantine as local
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode
from tests.adaptive_cases import AdaptiveMixin
from tests.dsm_transactions import UnchangedMixin, WorkflowCases


def clone(target, command, source):
    """Supply synthetic bytes in lieu of the Linux FICLONE ioctl."""
    if command != 0x40049409:
        raise AssertionError(command)
    os.lseek(source, 0, os.SEEK_SET)
    os.write(target, os.read(source, 1024))


def rename(source, name, target, new):
    """Emulate NOREPLACE in our private single-process test directory."""
    if new in os.listdir(target):
        raise FileExistsError(new)
    os.rename(name, new, src_dir_fd=source, dst_dir_fd=target)


class LocalTests(AdaptiveMixin, UnchangedMixin, WorkflowCases, unittest.TestCase):
    """Run all portable scenarios without root, a NAS or Btrfs."""

    def setUp(self):
        volume = Path(tempfile.gettempdir()).resolve()
        self._make_tree(volume, [volume] * 3)
        self.enter_patch(
            patch.object(
                verification_cache,
                "ROOT",
                (os.geteuid(), self.paths.run_dir.stat().st_gid),
            )
        )
        for module, name in (
            (filesystem, "enforce_inherited_synology_acl"),
            (local, "_protect"),
            (journal_store, "validate_journal_directory"),
            (manifests, "validate_manifest_storage"),
            (transaction_state, "validate_manifest_storage"),
        ):
            self.enter_patch(patch.object(module, name))
        self.enter_patch(patch.object(filesystem, "_mount", return_value=1))
        self.enter_patch(patch.object(filesystem, "_btrfs_fsid", return_value=b"same"))
        self.enter_patch(patch.object(filesystem.fcntl, "ioctl", side_effect=clone))
        self.enter_patch(
            patch.object(filesystem, "rename_noreplace_at", side_effect=rename)
        )
        self.enter_patch(
            patch.object(
                workflows,
                "load_sync_journal",
                side_effect=lambda: (
                    self.journal() if self.paths.journal_file.exists() else None
                ),
            )
        )

    def test_recovery_fingerprint(self):
        """Use the original fingerprint even when inode status changes."""
        path = self.original
        files = inventory.inventory_directory(self.source)
        entry = files[path.name]
        self.assertEqual(entry["ctime_ns"], path.stat().st_ctime_ns)
        sources = {"primary": files, "upload": {}}
        original = journal_store.recovery_fingerprint(sources)
        entry["ctime_ns"] += 1
        self.assertEqual(original, journal_store.recovery_fingerprint(sources))
        for metadata in files.values():
            del metadata["ctime_ns"]
        encoded = json.dumps(sources, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(original, hashlib.sha256(encoded).hexdigest())
        entry["sha256"] = "0" * 64
        self.assertNotEqual(original, journal_store.recovery_fingerprint(sources))

    def test_single_scan(self):
        """Enumerate each directory once during inventory."""
        self.initialize()
        nested = self.source / "nested"
        nested.mkdir()
        (nested / "new.jpg").write_bytes(b"new")
        with patch.object(os, "scandir", wraps=os.scandir) as scan, patch.object(
            os, "listdir", side_effect=AssertionError("duplicate enumeration")
        ):
            files = inventory.inventory_directory(self.source)
        self.assertEqual(scan.call_count, 2)
        self.assertIn("nested/new.jpg", files)

    def test_ignored_symlink(self):
        """Metadata names cannot hide symlinks after removing the old scan."""
        self.initialize()
        (self.target / "@eaDir").symlink_to(self.source)
        with self.assertRaisesRegex(SynoPhotosError, "Symbolic link"):
            workflows.synchronize_all(dry_run=True)

    def test_check_overlapping_directories(self):
        """Check and sync fail before scanning nested media trees."""
        self.initialize()
        with patch.object(
            config, "load_validated_manifest", return_value={"files": {}}
        ), patch.object(
            inventory,
            "inventory_directory",
            side_effect=AssertionError("unexpected scan"),
        ):
            album = config.load_config(self.paths.album_config_dir / "album.json")
            album["sources"][0]["upload"] = self.source / "nested"
            with patch.object(config, "load_config", return_value=album):
                for command in (config.validate_all_configs, workflows.synchronize_all):
                    with self.assertRaises(SynoPhotosError) as error:
                        command()
                    self.assertEqual(error.exception.code, ExitCode.ERROR_DIRECTORY)

    def test_directory_layout(self):
        """Reject overlap before inventory for check and sync, even within an album."""
        album = {
            "name": "A",
            "target": self.target,
            "sources": [{"source": self.source, "upload": self.upload}],
        }
        for path in (self.source, self.upload / "nested", self.target.parent):
            other = {
                "name": "B",
                "target": path,
                "sources": [
                    {
                        "source": self.source.parent / "other",
                        "upload": self.upload.parent / "in",
                    }
                ],
            }
            with self.subTest(path=path), self.assertRaises(SynoPhotosError) as error:
                config.validate_directory_layout([album, other])
            self.assertEqual(error.exception.code, ExitCode.ERROR_DIRECTORY)
        album["sources"].append({"source": self.upload})
        with self.assertRaises(SynoPhotosError):
            config.validate_directory_layout([album])

    def test_mount(self):
        """A different mount defeats a matching device number."""
        with patch.object(filesystem, "_mount", side_effect=[1, 2]):
            with self.assertRaises(SynoPhotosError):
                workflows.initialize_album("album")
        self.assertFalse(self.photo.exists())

    def test_link(self):
        """Reject a symlink in place of the private tree."""
        self.private.rmdir()
        self.private.symlink_to(self.target)
        with self.assertRaises(SynoPhotosError):
            workflows.initialize_album("album")
        self.assertEqual(list(self.target.iterdir()), [])

    def test_unexpected_exdev(self):
        """A failed atomic move must never be retried as a copy."""
        self.initialize()
        self.original.unlink()
        before = self.photo.stat()
        with patch.object(
            execution,
            "move_durable",
            side_effect=OSError(errno.EXDEV, "cross-device"),
        ):
            with self.assertRaises(SynoPhotosError):
                workflows.synchronize_all()
        self.assertTrue(os.path.samestat(before, self.photo.stat()))
        self.assertEqual(self.journal()["state"], "rolled_back")

    def test_legacy_excluded_operation(self):
        """Do not resume an older Photos-to-Uploads copy of a sidecar."""
        self.initialize()
        extra = self.target / "._item.jpg"
        extra.write_bytes(b"resource")
        with patch.object(
            inventory, "is_excluded_file", return_value=False
        ), patch.object(
            workflows, "execute_sync_operations", side_effect=KeyboardInterrupt
        ), self.assertRaises(
            KeyboardInterrupt
        ):
            workflows.synchronize_all()
        before = self.journal()
        with self.assertRaises(SynoPhotosError) as error:
            workflows.synchronize_all()
        self.assertEqual(error.exception.code, ExitCode.ERROR_RECOVERY)
        self.assertEqual(self.journal(), before)
        self.assertFalse((self.upload / extra.name).exists())
        self.assertEqual(extra.read_bytes(), b"resource")

    def test_legacy_excluded_initial_manifest(self):
        """Protect a pending initial manifest even without metadata copies."""
        for folder in (self.source, self.target):
            (folder / "legacy.tmp").write_bytes(b"old")
        with patch.object(
            inventory, "is_excluded_file", return_value=False
        ), patch.object(
            workflows, "commit_sync_manifests", side_effect=KeyboardInterrupt
        ), self.assertRaises(
            KeyboardInterrupt
        ):
            workflows.initialize_album("album")
        before = self.journal()
        with self.assertRaisesRegex(SynoPhotosError, "previous version"):
            workflows.initialize_album("album")
        self.assertEqual(self.journal(), before)

    def test_excluded_files_during_resume(self):
        """A new ignored file does not invalidate a current recovery fingerprint."""
        self.initialize()
        self.original.write_bytes(b"updated")
        with patch.object(
            workflows, "commit_sync_manifests", side_effect=KeyboardInterrupt
        ), self.assertRaises(KeyboardInterrupt):
            workflows.synchronize_all()
        (self.source / "new.tmp").touch()
        workflows.synchronize_all()
        self.assertFalse((self.target / "new.tmp").exists())
        self.assertEqual(self.photo.read_bytes(), b"updated")
        self.assertFalse(self.paths.journal_file.exists())

    def test_old_journal(self):
        """Never adopt an old in-progress journal."""
        with self.assertRaises(SynoPhotosError):
            journal_store.validate_journal_data(
                {"format_version": 1, "state": "running"}
            )


class ACLTests(unittest.TestCase):
    """Use the archive and ACL responses observed on DSM 7.4.1."""

    @staticmethod
    def check(*responses):
        """Simulate both descriptor-based synoacltool queries."""
        with patch.object(filesystem.subprocess, "run", side_effect=responses):
            filesystem.check_linux_mode(7)

    def test_linux_mode(self):
        """Require both markers even when the diagnostic is on stderr."""
        message = "(synoacltool.c, 596)It's Linux mode\n"
        for stdout, stderr in ((message, ""), ("", message)):
            self.check(
                subprocess.CompletedProcess([], 0, "Archive: None \n", ""),
                subprocess.CompletedProcess([], 255, stdout, stderr),
            )

    def test_archive_flags(self):
        """Reject inherited or explicit ACLs and failed archive queries."""
        for flags in ("is_inherit,is_support_ACL", "has_ACL,is_support_ACL", "Unknown"):
            with self.assertRaises(SynoPhotosError):
                self.check(subprocess.CompletedProcess([], 0, "Archive: " + flags, ""))
        with self.assertRaises(SynoPhotosError):
            self.check(subprocess.CompletedProcess([], 1, "Archive: None", ""))

    def test_ambiguous_result(self):
        """A failed query alone cannot establish Linux mode."""
        for result in (
            subprocess.CompletedProcess([], 255, "", "Permission denied"),
            subprocess.CompletedProcess([], 0, "It's Linux mode", ""),
            subprocess.CompletedProcess([], 255, "It's Linux mode", "ACL version: 1"),
            OSError("missing tool"),
        ):
            with self.assertRaises(SynoPhotosError):
                self.check(
                    subprocess.CompletedProcess([], 0, "Archive: None", ""), result
                )
