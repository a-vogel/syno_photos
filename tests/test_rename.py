"""Portable rename checks with real directories and injected DSM boundaries."""

import json
import os
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from _syno_photos import (
    config,
    filesystem,
    journal_store,
    manifests,
    rename,
    scheduler,
    settings,
    workflows,
)
from _syno_photos import rename_transaction as transaction
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode
from tests.test_create import AlbumFixture


def _move(parent, old, destination, new):
    if old == new or parent != destination:
        raise AssertionError("Expected same-parent move")
    os.rename(old, new, src_dir_fd=parent, dst_dir_fd=destination)


class RenameFixture(AlbumFixture):
    """Use a private initialized album with a pre-existing manifest backup."""

    def setUp(self):
        super().setUp()
        self.invoke("yes", "no")
        self.new = self.target.with_name("New")
        self.manifest = self.paths.manifest_dir / "id.json"
        self.backup = self.manifest.with_suffix(".json.bak")
        content = manifests.create_empty_manifest(config.load_config(self.album))
        for path in (self.manifest, self.backup):
            path.write_text(
                json.dumps(content, indent=2 if path == self.backup else None),
                encoding="utf-8",
            )
            path.chmod(0o600)
        self.originals = self.snapshot()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(
            patch.object(settings, "load", side_effect=lambda _: settings.current)
        )
        stack.enter_context(patch.object(rename, "warn_stale_journal_temps"))
        stack.enter_context(patch.object(filesystem, "rename_noreplace_at", _move))
        stack.enter_context(patch.object(manifests, "validate_manifest_storage"))
        original = Path.lstat

        def inspect(path):
            info = original(path)
            if path == self.paths.journal_file:
                fields = list(info)
                fields[4] = 0
                return os.stat_result(fields)
            return info

        stack.enter_context(patch.object(Path, "lstat", inspect))

    def snapshot(self):
        """Compare all metadata byte for byte."""
        return [p.read_bytes() for p in (self.album, self.manifest, self.backup)]

    @staticmethod
    def run_rename(*answers, preview=False, recover=False):
        """Drive the public interactive workflow."""
        with patch("builtins.input", side_effect=answers):
            rename.rename_album("id", preview, recover, None)


class VerificationRenameTests(RenameFixture):
    """Check integration with adaptive verification."""

    def test_verification_cache(self):
        """Invalidate only after confirmation and before the rename."""
        with patch.object(rename.verification_cache, "invalidate_if_present") as retire:
            self.run_rename("New", preview=True)
            self.run_rename("New", "")
            retire.assert_not_called()
            self.run_rename("New", "yes")
            retire.assert_called_once_with("id")


class RenameTests(RenameFixture):
    """Check Rename behavior."""

    def test_surrounding_quotes(self):
        """Retry accidental quotes and keep intentional ones on confirmation."""
        name = "Summer of '69"
        self.run_rename(f'"{name}"', "", name, "yes")
        self.assertTrue(self.target.with_name(name).is_dir())
        self.assertEqual(config.load_config(self.album)["name"], name)

        name = "'A title'"
        self.run_rename(name, "y", "yes")
        self.assertTrue(self.target.with_name(name).is_dir())

    def test_photo_request_notice(self):
        """Show the risk in previews and before asking for confirmation."""
        with self.assertLogs(level="INFO") as preview:
            self.run_rename("New", preview=True)
        self.assertIn("outside the synchronized album", " ".join(preview.output))

        def confirm(_prompt):
            text = " ".join(actual.output)
            self.assertIn("Disable Photo Requests", text)
            self.assertIn("recreate the old folder", text)
            self.assertIn("outside the synchronized album", text)
            return "yes"

        with self.assertLogs(level="INFO") as actual, patch.object(
            rename, "ask_name", return_value="New"
        ), patch.object(rename, "ask", side_effect=confirm):
            rename.rename_album("id", False, False, None)
        self.assertTrue(self.new.exists())
        self.assertTrue(all(r.levelname == "INFO" for r in actual.records))

    def test_preview_cancel(self):
        """Neither preview nor default refusal publishes metadata."""
        self.run_rename("New", preview=True)
        self.run_rename("New", "")
        self.assertEqual(self.originals, self.snapshot())
        self.assertFalse(self.new.exists())
        self.assertFalse(self.paths.journal_file.exists())

    def test_changed_destination(self):
        """An intervening folder creation must not pause the confirmed task."""
        task = scheduler.Task("test", 1, True)
        settings.current = replace(self.paths, scheduler_task=task.name)

        def answer(prompt):
            if "Temporarily" in prompt:
                self.new.mkdir()
                return "yes"
            return "New"

        with patch.object(scheduler, "get_task", return_value=task), patch.object(
            scheduler, "change"
        ) as change, patch("sys.stdin.isatty", return_value=True), patch(
            "builtins.input", side_effect=answer
        ), self.assertRaises(
            SynoPhotosError
        ):
            rename.rename_album("id", False, False, None)
        change.assert_not_called()
        self.assertEqual(self.originals, self.snapshot())
        self.assertTrue(self.new.is_dir())

    def test_rename(self):
        """Preserve file identity and rotate the previous manifest."""
        image = self.target / "file.jpg"
        image.write_bytes(b"photo")
        inode = image.stat().st_ino
        task = scheduler.Task("test", 1, True)
        settings.current = replace(self.paths, scheduler_task=task.name)
        with patch.object(scheduler, "get_task", return_value=task), patch.object(
            scheduler, "change", side_effect=lambda t, v: replace(t, enabled=v)
        ) as change, patch("sys.stdin.isatty", return_value=True):
            self.run_rename("New", "yes")
        self.assertEqual([c.args[1] for c in change.call_args_list], [False, True])
        self.assertEqual((self.new / image.name).stat().st_ino, inode)
        self.assertEqual(self.backup.read_bytes(), self.originals[1])
        self.assertEqual(config.load_config(self.album)["target"], self.new)
        self.assertEqual(json.loads(self.manifest.read_bytes())["album"], "New")
        self.assertFalse(self.paths.journal_file.exists())

    def test_invalid_destination(self):
        """Block reserved names, traversal and existing entries."""
        self.new.mkdir()
        for name in ("New", "Album", "../New", "@eaDir", ".syno_photos_quarantine"):
            with self.subTest(name=name), self.assertRaises(SynoPhotosError):
                self.run_rename(name, preview=True)

    def test_write_failure(self):
        """A failed manifest replacement rolls back the directory and both JSONs."""
        original = os.replace

        def fail(source, destination):
            if destination == self.manifest:
                raise OSError("injected failure")
            original(source, destination)

        with patch("os.replace", side_effect=fail), self.assertRaises(SynoPhotosError):
            self.run_rename("New", "yes")
        self.assertEqual(self.snapshot(), self.originals)
        self.assertTrue(self.target.exists())
        self.assertFalse(self.paths.journal_file.exists())

    def test_recover(self):
        """Simulate process loss after metadata installation, before commit."""
        with patch.object(
            transaction, "_finish", side_effect=SystemExit
        ), self.assertRaises(SystemExit):
            self.run_rename("New", "y")
        with self.assertRaises(SynoPhotosError) as error:
            workflows.synchronize_all(True)
        self.assertEqual(error.exception.code, ExitCode.ERROR_JOURNAL)
        with self.assertLogs(level="INFO") as logs:
            self.run_rename(preview=True, recover=True)
        self.assertIn("before rollback", " ".join(logs.output))
        self.assertTrue(self.new.exists())
        self.target.mkdir()
        with self.assertRaises(SynoPhotosError):
            self.run_rename("yes", recover=True)
        self.target.rmdir()
        self.run_rename("yes", recover=True)
        self.assertEqual(self.snapshot(), self.originals)
        self.assertTrue(self.target.exists())
        self.assertIsNone(journal_store.load_sync_journal())

    def _task_changes(self, enabled=True):
        """Install a fake DSM task and record every requested transition."""
        task = scheduler.Task("test", 1, enabled)
        settings.current = replace(self.paths, scheduler_task=task.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("sys.stdin.isatty", return_value=True))
        stack.enter_context(patch.object(scheduler, "get_task", return_value=task))
        return stack.enter_context(
            patch.object(
                scheduler, "change", side_effect=lambda t, v: replace(t, enabled=v)
            )
        )

    def test_disabled_task(self):
        """Never enable a task that was disabled by the administrator."""
        change = self._task_changes(False)
        self.run_rename("New", "yes")
        change.assert_not_called()
        self.assertTrue(self.new.is_dir())

    def test_pause_failure(self):
        """A rejected pause must leave the entire album untouched."""
        change = self._task_changes()
        change.side_effect = scheduler.SchedulerError("pause failed")
        with self.assertRaises(SynoPhotosError) as error:
            self.run_rename("New", "yes")
        self.assertEqual(error.exception.code, ExitCode.ERROR_SCHEDULER)
        self.assertEqual(self.snapshot(), self.originals)
        self.assertTrue(self.target.is_dir())
        self.assertFalse(self.paths.journal_file.exists())

    def test_resume_failure(self):
        """A failed reactivation cannot undo a committed rename."""
        change = self._task_changes()
        change.side_effect = [
            scheduler.Task("test", 1, False),
            scheduler.SchedulerError("resume failed"),
        ]
        with self.assertRaises(SynoPhotosError) as error:
            self.run_rename("New", "yes")
        self.assertEqual(error.exception.code, ExitCode.ERROR_SCHEDULER)
        self.assertEqual(config.load_config(self.album)["target"], self.new)
        self.assertFalse(self.paths.journal_file.exists())
        self.assertEqual(change.call_count, 2)

    def test_task_replaced(self):
        """A different task ID invalidates consent even with the same name."""
        change = self._task_changes()
        with patch.object(
            scheduler,
            "get_task",
            side_effect=[
                scheduler.Task("test", 1, True),
                scheduler.Task("test", 2, True),
            ],
        ), self.assertRaises(SynoPhotosError) as error:
            self.run_rename("New", "yes")
        change.assert_not_called()
        self.assertEqual(error.exception.code, ExitCode.ERROR_SCHEDULER)
        self.assertEqual(self.snapshot(), self.originals)

    def test_rollback_resume(self):
        """Restore an automatic pause after a verified rollback."""
        change = self._task_changes()
        with patch.object(
            filesystem, "rename_noreplace_at", side_effect=OSError("busy")
        ), self.assertRaises(SynoPhotosError):
            self.run_rename("New", "yes")
        self.assertEqual([c.args[1] for c in change.call_args_list], [False, True])
        self.assertEqual(self.snapshot(), self.originals)
        self.assertFalse(self.paths.journal_file.exists())

    def test_incomplete_rollback(self):
        """Keep sync paused until recovery when undo fails."""
        change = self._task_changes()

        def move(parent, old, destination, new):
            if old == "New":
                raise OSError("undo failed")
            _move(parent, old, destination, new)
            raise OSError("after move")

        with patch.object(filesystem, "rename_noreplace_at", move), self.assertRaises(
            SynoPhotosError
        ) as error:
            self.run_rename("New", "yes")
        self.assertEqual(error.exception.code, ExitCode.ERROR_ROLLBACK)
        self.assertEqual([c.args[1] for c in change.call_args_list], [False])
        self.assertTrue(self.paths.journal_file.exists())
        self.assertTrue(self.new.is_dir())
        settings.current = self.paths
        self.run_rename("yes", recover=True)
        self.assertTrue(self.target.is_dir())
        self.assertEqual(self.snapshot(), self.originals)

    def test_intermediate_states(self):
        """Recover across each publication boundary with no previous backup."""
        self.backup.unlink()
        replace_file = os.replace
        with patch.object(
            transaction.RenamePlan, "apply", side_effect=SystemExit
        ), self.assertRaises(SystemExit):
            self.run_rename("New", "yes")
        self.run_rename("yes", recover=True)
        for stop in (self.album, self.backup, self.manifest):

            def interrupt(src, dst, point=stop):
                replace_file(src, dst)
                if dst == point:
                    raise SystemExit

            with self.subTest(stop=stop), patch(
                "os.replace", interrupt
            ), self.assertRaises(SystemExit):
                self.run_rename("New", "yes")
            self.run_rename("yes", recover=True)
            self.assertTrue(self.target.is_dir())
            self.assertFalse(self.backup.exists())
            self.assertEqual(self.manifest.read_bytes(), self.originals[1])
            self.assertEqual(self.album.read_bytes(), self.originals[0])
            self.assertFalse(self.paths.journal_file.exists())

    def test_foreign_metadata(self):
        """Keep unexpected external edits and the recovery record intact."""
        with patch.object(
            transaction, "_finish", side_effect=SystemExit
        ), self.assertRaises(SystemExit):
            self.run_rename("New", "yes")
        self.album.write_bytes(b"{}")
        with self.assertRaises(SynoPhotosError) as error:
            self.run_rename("yes", recover=True)
        self.assertEqual(error.exception.code, ExitCode.ERROR_RECOVERY)
        self.assertEqual(self.album.read_bytes(), b"{}")
        self.assertTrue(self.new.exists())
        self.assertTrue(self.paths.journal_file.exists())

    def test_substituted_folder(self):
        """Refuse a different directory even if the original name is absent."""
        with patch.object(
            transaction, "_finish", side_effect=SystemExit
        ), self.assertRaises(SystemExit):
            self.run_rename("New", "yes")
        saved = self.new.with_name("Saved")
        self.new.rename(saved)
        self.new.mkdir()
        state = self.snapshot()
        with self.assertRaises(SynoPhotosError):
            self.run_rename("yes", recover=True)
        self.assertEqual(self.snapshot(), state)
        self.assertFalse(self.target.exists())
        self.assertTrue(self.paths.journal_file.exists())
        self.new.rmdir()
        saved.rename(self.new)
        self.run_rename("yes", recover=True)
        self.assertEqual(self.snapshot(), self.originals)
