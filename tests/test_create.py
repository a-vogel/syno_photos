"""Interactive album creation in isolated directories."""

import json
import os
import stat
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from unittest.mock import call, patch

from _syno_photos import (
    cli,
    config,
    create,
    filesystem,
    locks,
    scheduler,
    settings,
    workflows,
)
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode


class AlbumFixture(unittest.TestCase):
    """Use real paths, JSON and locks without DSM tools."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        paths = settings.Paths(
            root,
            root / "projects",
            root / "photos",
            root / "albums",
            root / "manifests",
            root / "run",
            root / "log",
        )
        self.paths = paths
        self.album = paths.album_config_dir / "id.json"
        self.upload = paths.project_root / "one" / "Uploads"
        self.target = paths.photos_root / "Album"
        for folder in (
            paths.photos_root,
            paths.album_config_dir,
            paths.manifest_dir,
            paths.run_dir,
            self.upload.parent / "src",
            paths.project_root / "two/src",
        ):
            folder.mkdir(mode=0o700, parents=True)
        stack.enter_context(patch.object(settings, "current", paths))
        stack.enter_context(patch.object(create, "warn_stale_journal_temps"))
        stack.enter_context(patch.object(locks, "ROOT_UID", os.geteuid()))
        stack.enter_context(patch.object(filesystem, "_btrfs_fsid", return_value="fs"))
        stack.enter_context(patch.object(filesystem, "enforce_inherited_synology_acl"))
        stack.enter_context(patch.object(workflows.local, "preflight"))
        stack.enter_context(
            patch("_syno_photos.journal_store.validate_journal_directory")
        )
        self.answers = ["Album", "id", "one", "src", "", "two", "src", ""]

    def invoke(self, *extra, preview=False):
        """Supply answers in prompt order."""
        with patch("builtins.input", side_effect=self.answers + list(extra)):
            create.create_album(preview)


class InitializationTests(AlbumFixture):
    """Check optional initialization after publishing the configuration."""

    def test_retry_confirmation_lock(self):
        """Retry contention without asking for approval again on an unchanged plan."""
        self.answers.append("yes")
        with ExitStack() as stack:

            def answer(prompt):
                if "Initialize" in prompt:
                    stack.enter_context(locks.ProcessLock())
                    return "yes"
                if "retry" in prompt:
                    stack.close()
                    return ""
                return self.answers.pop(0)

            with patch("builtins.input", side_effect=answer) as ask, patch.object(
                workflows, "execute_initial_plan"
            ) as execute:
                create.create_album(False)
        self.assertIn("retry", ask.call_args.args[0])
        self.assertFalse(execute.call_args.kwargs["dry_run"])

    def test_new_target(self):
        """Even empty inventories require confirmation after a target change."""
        self.answers.append("yes")
        prompts = []

        def answer(prompt):
            if "Initialize" not in prompt:
                return self.answers.pop(0)
            prompts.append(prompt)
            if len(prompts) == 1:
                (self.paths.photos_root / "Other").mkdir()
                data = config.read_config_file(self.album)
                data["photos_target"] = "Other"
                self.album.write_text(json.dumps(data), encoding="utf-8")
                return "yes"
            return "no"

        with patch("builtins.input", side_effect=answer):
            create.create_album(False)
        self.assertEqual(len(prompts), 2)
        self.assertFalse(list(self.paths.manifest_dir.iterdir()))

    def test_confirm_initialization(self):
        """Apply the freshly verified plan only after a second confirmation."""
        with patch.object(workflows, "execute_initial_plan") as execute:
            self.invoke("yes", "y")
        self.assertEqual(
            [call.kwargs["dry_run"] for call in execute.call_args_list], [True, False]
        )
        self.assertEqual(execute.call_args.args[2]["files"], {})

    def test_quoted_album_id(self):
        """Retry only the ID and preserve spaces in the replacement."""
        self.answers[1:2] = ['"My Album"', "n", "My Album"]
        self.invoke("yes", "no")
        self.assertTrue((self.paths.album_config_dir / "My Album.json").is_file())

    def test_deferred(self):
        """Retain the settings path when explicitly deferring initialization."""
        with patch(
            "builtins.input", side_effect=self.answers + ["yes", "no"]
        ), self.assertLogs(level="INFO") as logs:
            create.create_album(False, "/test path/custom.json")
        self.assertIn(
            "--config '/test path/custom.json' init --album id --dry-run",
            " ".join(logs.output),
        )
        self.assertTrue(self.album.exists())
        self.assertFalse(list(self.paths.manifest_dir.iterdir()))

    def test_cancel_initialization(self):
        """Report that the configuration already exists on EOF."""
        with self.assertRaisesRegex(SynoPhotosError, "Configuration saved") as error:
            self.invoke("y", EOFError())
        self.assertEqual(error.exception.code, ExitCode.ERROR_ARGUMENTS)
        self.assertTrue(self.album.is_file())

    def test_initial_conflict(self):
        """Conflicts prevent the second prompt and preserve both originals."""
        self.target.mkdir()
        photo = self.target / "file.jpg"
        source = self.upload.parent / "src/file.jpg"
        photo.write_bytes(b"one")
        source.write_bytes(b"two")
        with self.assertRaisesRegex(
            SynoPhotosError, "Initial content conflict"
        ) as error:
            self.invoke("yes")
        self.assertEqual(error.exception.code, ExitCode.ERROR_CONFLICT)
        self.assertTrue(self.album.exists())
        self.assertEqual(photo.read_bytes(), b"one")
        self.assertEqual(source.read_bytes(), b"two")
        self.assertFalse(self.paths.journal_file.exists())

    def test_reconfirm(self):
        """A same-size edit with the same timestamp needs fresh approval."""
        source = self.upload.parent / "src/file.jpg"
        source.write_bytes(b"old")
        before = source.stat()
        prompts = []
        self.answers.append("y")

        def answer(prompt):
            if "Initialize" not in prompt:
                return self.answers.pop(0)
            prompts.append(prompt)
            with locks.ProcessLock():
                if len(prompts) == 1:
                    source.write_bytes(b"new")
                    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
                    return "yes"
                return "no"

        with patch("builtins.input", side_effect=answer):
            create.create_album(False)
        self.assertEqual(len(prompts), 2)
        self.assertFalse((self.target / source.name).exists())
        self.assertFalse(list(self.paths.manifest_dir.iterdir()))

    def test_journal_after_preview(self):
        """Never resume another transaction through the interactive command."""
        self.answers.append("y")

        def answer(prompt):
            if "Initialize" in prompt:
                self.paths.journal_file.write_bytes(b"pending")
                return "yes"
            return self.answers.pop(0)

        with patch("builtins.input", side_effect=answer), self.assertRaises(
            SynoPhotosError
        ) as error:
            create.create_album(False)
        self.assertEqual(error.exception.code, ExitCode.ERROR_JOURNAL)
        self.assertEqual(self.paths.journal_file.read_bytes(), b"pending")


class CreateTests(AlbumFixture):
    """Check album creation without applying the initialization plan."""

    def test_create(self):
        """Both sources survive serialization and no manifest is created."""
        self.invoke("yes", "no")
        self.assertTrue(self.upload.is_dir())
        self.assertTrue(self.target.is_dir())
        self.assertEqual(len(config.load_config(self.album)["sources"]), 2)
        self.assertEqual(stat.S_IMODE(self.album.stat().st_mode), 0o600)
        self.assertFalse(list(self.paths.manifest_dir.iterdir()))
        (self.upload.parent / "other").mkdir()
        self.answers = ["Other", "id", "new", "one", "other", "OtherUploads", ""]
        self.invoke("yes", "no")
        self.assertTrue((self.album.parent / "new.json").exists())

    def test_nested_sources(self):
        """Reject a secondary inside the primary before creating any folders."""
        (self.upload.parent / "src/sub").mkdir()
        self.answers[5:7] = ["one", "src/sub"]
        for preview in (True, False):
            with self.assertRaisesRegex(SynoPhotosError, "Overlapping") as error:
                self.invoke("yes", preview=preview)
            self.assertEqual(error.exception.code, ExitCode.ERROR_DIRECTORY)
            for path in (self.upload, self.target, self.album):
                self.assertFalse(path.exists())

    def test_other_album_layout(self):
        """Include uninitialized albums in create and init, even in preview."""
        self.invoke("yes", "no")
        (self.upload.parent / "src/sub").mkdir()
        self.answers = ["Other", "other", "one", "src/sub", "Incoming", ""]
        target = self.paths.photos_root / "Other"
        upload = self.upload.parent / "Incoming"
        other = self.album.parent / "other.json"
        for preview in (True, False):
            with self.assertRaisesRegex(SynoPhotosError, "Overlapping"):
                self.invoke("yes", preview=preview)
            for path in (target, upload, other):
                self.assertFalse(path.exists())

        target.mkdir()
        upload.mkdir()
        data = config.read_config_file(self.album)
        data.update(name="Other", photos_target="Other", secondary=[])
        data["primary"].update(source_folder="src/sub", upload_folder="Incoming")
        other.write_text(json.dumps(data), encoding="utf-8")
        with patch.object(
            workflows, "load_sync_journal", return_value=None
        ), patch.object(workflows, "inventory_initial_state") as inventory:
            for preview in (True, False):
                with self.assertRaisesRegex(SynoPhotosError, "Overlapping") as error:
                    workflows.initialize_album("other", dry_run=preview)
                self.assertEqual(error.exception.code, ExitCode.ERROR_DIRECTORY)
            inventory.assert_not_called()
        self.assertFalse(list(self.paths.manifest_dir.iterdir()))

    def test_layout_after_confirmation(self):
        """Recheck a new conflicting album added while waiting for confirmation."""
        self.invoke("yes", "no")
        self.answers = ["Album/Nested", "other", "one", "other", "Incoming", ""]
        (self.upload.parent / "other").mkdir()
        hidden = self.album.with_suffix(".pending")
        self.album.rename(hidden)

        def answer(prompt):
            if "y/N" in prompt:
                hidden.rename(self.album)
                return "yes"
            return self.answers.pop(0)

        with patch("builtins.input", side_effect=answer):
            with self.assertRaisesRegex(SynoPhotosError, "Overlapping"):
                create.create_album(False)
        self.assertFalse((self.target / "Nested").exists())
        self.assertFalse((self.upload.parent / "Incoming").exists())
        self.assertFalse((self.album.parent / "other.json").exists())

    def test_defaults(self):
        """Keep the original leaf and normalize only the ID."""
        (self.paths.photos_root / "Music").mkdir()
        self.answers = ["Music/Summer of '69", "", "one", "src", "", ""]
        self.invoke("yes", "no")
        data = config.read_config_file(self.album.parent / "Summerof69.json")
        self.assertEqual(data["name"], "Summer of '69")
        self.assertEqual(data["photos_target"], "Music/Summer of '69")

    def test_normalization(self):
        """Remove punctuation, preserving case, hyphens and underscores."""
        self.answers = ["Müller & Schmidt-Österreich_ß", "", "one", "src", "", ""]
        self.invoke("yes", "no")
        self.assertTrue(
            (self.album.parent / "MuellerSchmidt-Oesterreich_ss.json").exists()
        )

    def test_empty_suggestion(self):
        """Require manual input when the suggested ID would be empty."""
        self.answers = ["!!!", "", "manual", "one", "src", "", ""]
        self.invoke("yes", "no")
        self.assertTrue((self.album.parent / "manual.json").exists())

    def test_preview_cancel(self):
        """Preview and declining confirmation leave no album or lock file."""
        self.invoke(preview=True)
        self.invoke("")
        for path in (self.album, self.upload, self.target, self.paths.lock_file):
            self.assertFalse(path.exists())

    def test_absolute_inputs(self):
        """Retry absolute paths even when they point inside the configured roots."""
        self.target.mkdir()
        self.answers = [
            str(self.target),
            "Album",
            "id",
            str(self.upload.parent),
            "one",
            "src",
            "",
            str(self.paths.project_root / "two"),
            "two",
            "src",
            "",
        ]
        self.invoke("yes", "no")
        data = config.read_config_file(self.album)
        self.assertEqual(data["photos_target"], "Album")
        self.assertEqual(data["primary"]["project"], "one")
        self.assertEqual(data["secondary"][0]["project"], "two")

    def test_duplicate_target(self):
        """A different project cannot reuse the same relative Photos target."""
        self.invoke("y", "no")
        with patch("builtins.input", side_effect=["Album", KeyboardInterrupt()]) as ask:
            with self.assertRaisesRegex(SynoPhotosError, "cancelled"):
                create.create_album(False)
            self.assertEqual(ask.call_args_list[0], ask.call_args_list[1])
        uploads = self.paths.project_root / "two/Uploads"
        self.assertFalse(uploads.exists())
        uploads.mkdir()
        data = json.loads(self.album.read_text(encoding="utf-8"))
        data.update(name="Other", secondary=[])
        data["primary"]["project"] = "two"
        (self.album.parent / "other.json").write_text(
            json.dumps(data), encoding="utf-8"
        )
        with patch.object(workflows, "load_sync_journal", return_value=None):
            for preview in (True, False):
                with self.assertRaisesRegex(SynoPhotosError, "Duplicate Photos target"):
                    workflows.initialize_album("other", dry_run=preview)

    def test_validation(self):
        """Reject absent sources, traversal, reserved paths and duplicate sources."""
        self.answers = [
            ".syno_photos_quarantine",
            "../outside",
            "Album",
            "../invalid",
            "id",
            "missing",
            "one",
            "",
            "missing",
            "src",
            "../outside",
            "src",
            "Incoming",
            "bad",
            "two",
            "missing",
            "src",
            "one",
            "src",
            "other",
            "",
        ]
        (self.upload.parent / "other").mkdir()
        self.invoke("yes", "no")
        data = config.read_config_file(self.album)
        self.assertEqual(data["primary"]["upload_folder"], "Incoming")
        self.assertEqual(len(data["secondary"]), 2)
        self.assertFalse(self.upload.exists())

    def test_reuse(self):
        """Keep pre-existing directories and media untouched."""
        self.upload.mkdir()
        self.target.mkdir()
        media = self.target / "photo.jpg"
        media.write_bytes(b"existing")
        self.invoke("yes", "no")
        self.assertEqual(media.read_bytes(), b"existing")

    def test_symlink(self):
        """A symbolic link cannot stand in for the upload folder."""
        self.upload.symlink_to(self.paths.photos_root)
        self.answers.insert(5, "OtherUploads")
        self.invoke("y", "no")
        self.assertTrue((self.upload.parent / "OtherUploads").is_dir())
        self.assertTrue(self.upload.is_symlink())

    def test_cancel_lock(self):
        """Allow the user to cancel a busy lock prompt."""
        with locks.ProcessLock(), self.assertRaisesRegex(SynoPhotosError, "cancelled"):
            self.invoke(KeyboardInterrupt())
        self.assertFalse(self.album.exists())

    def test_pending(self):
        """Leave pending recovery alone."""
        self.paths.journal_file.touch()
        with self.assertRaisesRegex(SynoPhotosError, "recovery"):
            self.invoke("y", "no")

    def test_busy(self):
        """Retry twice, releasing a real competing lock at the second prompt."""
        retries = []
        with ExitStack() as stack:
            stack.enter_context(locks.ProcessLock())

            def answer(prompt):
                if "retry" in prompt:
                    retries.append(prompt)
                    if len(retries) == 2:
                        stack.close()
                    return ""
                return self.answers.pop(0)

            with patch("builtins.input", side_effect=answer):
                create.create_album(True)
        self.assertEqual(len(retries), 2)

    def test_invalid_lock(self):
        """An unsafe lock must fail without any retry prompt."""
        self.paths.lock_file.touch(mode=0o600)
        self.paths.lock_file.chmod(0o644)
        with self.assertRaisesRegex(SynoPhotosError, "0600"):
            self.invoke(preview=True)

    def test_changed_plan(self):
        """Recheck before writing after interactive confirmation."""

        def answer(prompt):
            if "y/N" in prompt:
                self.target.mkdir()
                return "yes"
            return self.answers.pop(0)

        with patch("builtins.input", side_effect=answer):
            with self.assertRaisesRegex(SynoPhotosError, "changed"):
                create.create_album(False)
        self.assertFalse(self.upload.exists())
        self.assertFalse(self.album.exists())


class SchedulerIntegrationTests(AlbumFixture):
    """Use the interactive workflow with an in-memory scheduler."""

    active = scheduler.Task("Example", 42, True)
    idle = replace(active, enabled=False)

    def setUp(self):
        super().setUp()
        settings.current = replace(self.paths, scheduler_task="Example")
        self.task = self.active
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.query = stack.enter_context(
            patch.object(scheduler, "get_task", side_effect=lambda name: self.task)
        )
        self.change = stack.enter_context(
            patch.object(scheduler, "change", side_effect=self.switch)
        )
        self.tty = stack.enter_context(patch("sys.stdin.isatty", return_value=True))
        self.execute = stack.enter_context(
            patch.object(workflows, "execute_initial_plan")
        )
        self.validate = stack.enter_context(
            patch(
                "_syno_photos.scheduler_guard.validate_all_configs",
                return_value=[{"config_path": self.album}],
            )
        )

    def switch(self, task, enabled):
        """Refuse stale identity like DSM preflight."""
        self.assertEqual(self.task, task)
        self.task = replace(task, enabled=enabled)
        return self.task

    def test_auto(self):
        """Pause once across both prompts and resume after manifest validation."""
        self.invoke("yes", "")
        self.assertEqual(
            self.change.call_args_list,
            [call(self.active, False), call(self.idle, True)],
        )
        self.validate.assert_called_once()
        self.assertFalse(self.execute.call_args.kwargs["dry_run"])

    def test_combined_prompt(self):
        """Both confirmations run unlocked and Enter accepts the second one."""
        prompts = []

        def answer(prompt):
            if self.answers:
                return self.answers.pop(0)
            with locks.ProcessLock():
                prompts.append(prompt)
                if len(prompts) == 1:
                    self.assertEqual(self.task, self.active)
                    self.assertIn("Example", prompt)
                    self.assertIn("disable", prompt)
                    self.assertIn("[y/N]", prompt)
                    return "yes"
                self.assertEqual(self.task, self.idle)
                self.assertIn("[Y/n]", prompt)
                return ""

        with patch("builtins.input", side_effect=answer):
            create.create_album(False)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(self.task, self.active)
        self.assertFalse(self.execute.call_args.kwargs["dry_run"])

    def test_newly_enabled(self):
        """No consent to pause a task shown as disabled."""
        self.query.side_effect = [self.idle, self.active]
        with self.assertRaises(scheduler.SchedulerError):
            self.invoke("yes")
        self.change.assert_not_called()
        self.assertFalse(self.album.exists())

    def test_standalone_default(self):
        """Standalone init still requires an explicit yes before pausing."""
        with patch.object(cli, "initialize_album") as initialize, patch(
            "builtins.input", return_value=""
        ) as ask:
            cli.initialize_interactively("id")
        self.assertIn("[y/N]", ask.call_args.args[0])
        self.change.assert_not_called()
        initialize.assert_not_called()

    def test_non_interactive_create(self):
        """Piped answers cannot authorize a scheduler change."""
        self.tty.return_value = False
        with self.assertRaises(scheduler.SchedulerError):
            self.invoke("yes", "")
        self.change.assert_not_called()
        self.assertFalse(self.album.exists())

    def test_pre_disabled(self):
        """No automatic restoration of a pre-existing pause."""
        self.task = self.idle
        self.invoke("yes", "yes")
        self.change.assert_not_called()
        self.assertFalse(self.execute.call_args.kwargs["dry_run"])

    def test_declined(self):
        """Declining management leaves no folder or configuration."""
        self.invoke("")
        self.assertFalse(self.album.exists())
        self.assertFalse(self.target.exists())
        self.change.assert_not_called()

    def test_defer(self):
        """Leave the task disabled when an album still needs its manifest."""
        self.invoke("yes", "no")
        self.change.assert_called_once_with(self.active, False)
        self.assertTrue(self.album.exists())

    def test_early_failure(self):
        """Restore the task when creation fails before publication."""
        with patch.object(create, "_mkdir", side_effect=OSError()), self.assertRaises(
            SynoPhotosError
        ):
            self.invoke("yes", "yes")
        self.assertFalse(self.album.exists())
        self.assertEqual(self.task, self.active)
        self.assertEqual(self.change.call_count, 2)

    def test_changed_task(self):
        """Do not write after a task replacement during confirmation."""
        self.query.side_effect = [self.active, replace(self.active, task_id=99)]
        with self.assertRaises(scheduler.SchedulerError):
            self.invoke("yes", "yes")
        self.change.assert_not_called()
        self.assertFalse(self.album.exists())

    def test_external_activation(self):
        """Stop when an administrator reactivates during the preview."""
        self.query.side_effect = [self.active, self.active, self.active]
        with self.assertRaises(scheduler.SchedulerError):
            self.invoke("yes", "")
        self.change.assert_called_once_with(self.active, False)
        self.assertEqual(self.execute.call_count, 1)

    def test_non_interactive(self):
        """Refuse to change an enabled task without a terminal."""
        self.tty.return_value = False
        with self.assertRaises(scheduler.SchedulerError):
            cli.initialize_interactively("id")
        self.change.assert_not_called()

    def test_no_manifest(self):
        """A recovery-only return is insufficient to re-enable synchronization."""
        self.validate.return_value = []
        with patch.object(cli, "initialize_album"), patch.object(
            cli, "warn_stale_journal_temps"
        ), patch("builtins.input", return_value="yes"), self.assertRaises(
            scheduler.SchedulerError
        ):
            cli.initialize_interactively("id")
        self.change.assert_called_once_with(self.active, False)

    def test_preview(self):
        """No task query during a create preview."""
        self.invoke(preview=True)
        self.query.assert_not_called()
        self.change.assert_not_called()

    def test_standalone(self):
        """A successful standalone init restores its own pause."""
        with patch.object(cli, "initialize_album") as initialize, patch.object(
            cli, "warn_stale_journal_temps"
        ), patch("builtins.input", return_value="yes"):
            cli.initialize_interactively("id")
        initialize.assert_called_once_with("id")
        self.assertEqual(self.task, self.active)
        self.assertEqual(self.change.call_count, 2)

    def test_pending_journal(self):
        """Leave the task paused if a completed run still has a journal."""

        def interrupted(_identifier):
            self.paths.journal_file.touch()

        with patch.object(
            cli, "initialize_album", side_effect=interrupted
        ), patch.object(cli, "warn_stale_journal_temps"), patch(
            "builtins.input", return_value="yes"
        ), self.assertRaises(
            scheduler.SchedulerError
        ):
            cli.initialize_interactively("id")
        self.change.assert_called_once_with(self.active, False)

    def test_initial_conflict(self):
        """Preserve the conflict code and our pause after publication."""
        self.execute.side_effect = SynoPhotosError("Conflict", ExitCode.ERROR_CONFLICT)
        with self.assertRaises(SynoPhotosError) as error:
            self.invoke("yes", "yes")
        self.assertEqual(error.exception.code, ExitCode.ERROR_CONFLICT)
        self.assertTrue(self.album.is_file())
        self.change.assert_called_once_with(self.active, False)

    def test_restore_failure(self):
        """Surface a failed reactivation without retrying."""

        def change(task, enabled):
            if enabled:
                raise scheduler.SchedulerError("Not confirmed")
            return self.switch(task, enabled)

        self.change.side_effect = change
        with self.assertRaises(scheduler.SchedulerError) as error:
            self.invoke("yes", "")
        self.assertEqual(error.exception.code, ExitCode.ERROR_SCHEDULER)
        self.assertEqual(self.change.call_count, 2)
