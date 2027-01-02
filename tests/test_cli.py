"""Exercise the CLI in isolated processes without touching DSM data."""

import fcntl
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = """
import logging, sys, os
from contextlib import nullcontext
from dataclasses import replace
os.environ.pop("DRY_RUN", None)
from pathlib import Path
from unittest.mock import patch
from _syno_photos import cli, config, execution, workflows, settings
from _syno_photos.exit_codes import ExitCode, warn
from _syno_photos.common import SynoPhotosError
directory = Path(sys.argv.pop(1))
settings.DEFAULT_CONFIG = directory / 'settings.conf'
load_settings = settings.load
settings.load = lambda filename: replace(load_settings(filename), run_dir=directory)
cli.require_root = lambda: None
cli.validate_data_volume = lambda *paths: None
cli.ProcessLock = lambda **kwargs: nullcontext()
cli.warn_stale_journal_temps = lambda: None
"""


class CliFixture(unittest.TestCase):
    """Check process status and both output streams for each invocation."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.log = self.directory / "run.log"
        paths = json.loads((ROOT / "syno_photos.json").read_text())
        self.albums = self.directory / "albums"
        self.albums.mkdir()
        paths.update(
            album_config_dir=str(self.albums),
            manifest_dir=str(self.directory),
            log_file=str(self.log),
        )
        self.settings = self.directory / "settings.conf"
        self.settings.write_text(json.dumps(paths))
        self.settings.chmod(0o600)

    def invoke(self, script, *args, quiet=False):
        """Optionally run through the same shell redirection as DSM."""
        command = [
            sys.executable,
            "-B",
            "-c",
            BOOTSTRAP + script + "\nsys.exit(cli.main())",
            str(self.directory),
            *args,
        ]
        if quiet:
            command = ["/bin/sh", "-c", 'exec "$@" > /dev/null', "task", *command]
        return subprocess.run(
            command,
            cwd=ROOT,
            text=True,
            check=False,
            capture_output=True,
        )


class PlanningWarningTests(CliFixture):
    """Check the warning lines that reach DSM with stdout redirected."""

    def check_warnings(self, conflict, code, messages):
        """Use identical relative paths in two albums with different owners."""
        script = f"""
from _syno_photos.planning import build_sync_plan
def sync(dry_run, full_check):
    path = "Canada/DSC0050.jpg"
    for album, owner in (("Summer of '69", "primary"), ("Winter 2027", "upload")):
        old = {{"source_id": owner, "sha256": "a"}}
        manifest = {{"album": album, "files": {{path: old}}}}
        current = {{"size": 1, "mtime_ns": 10, "sha256": "b"}}
        source = {{path: current}} if {conflict} else {{}}
        photos = {{path: dict(current, sha256="c")}}
        build_sync_plan(manifest, {{owner: source}}, photos)
cli.synchronize_all = sync
"""
        result = self.invoke(script, "sync", quiet=True)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertEqual(result.stdout, "")
        lines = result.stderr.splitlines()
        self.assertEqual(len(lines), 2)
        for line, album, message in zip(
            lines, ("Summer of '69", "Winter 2027"), messages
        ):
            self.assertTrue(
                line.endswith(f" WARN  [{album}] {message}: Canada/DSC0050.jpg"), line
            )

    def test_deletion_warnings(self):
        """Distinguish source and upload deletions in the scheduler email."""
        self.check_warnings(
            False,
            16,
            (
                "Source file deleted; Photos copy will be removed",
                "Upload deleted; Photos copy will be removed",
            ),
        )

    def test_conflict_warnings(self):
        """Identify the album for either conflict winner."""
        self.check_warnings(
            True,
            17,
            (
                "Source wins over Photos modification",
                "Photos wins over Uploads modification",
            ),
        )


class VerificationCliTests(CliFixture):
    """Check integration with adaptive verification."""

    def test_full_check(self):
        """Forward the override only for sync, with either preview spelling."""
        script = """
def sync(dry_run, full_check):
    print(dry_run, full_check)
cli.synchronize_all = sync
"""
        for args, expected in (
            (["sync"], "False False"),
            (["sync", "--full-check"], "False True"),
            (["sync", "--dry-run", "--full-check"], "True True"),
            (["--dry-run", "sync", "--full-check"], "True True"),
        ):
            result = self.invoke(script, *args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(expected, result.stdout)
        self.assertEqual(self.invoke(script, "check", "--full-check").returncode, 20)


class CliTests(CliFixture):
    """Check Cli behavior."""

    def test_external_log_rotation(self):
        """Follow the replacement file without losing or duplicating records."""
        result = self.invoke("""
def check():
    path = settings.current.log_file
    logging.info('before rotation')
    path.rename(path.with_suffix('.log.1'))
    path.touch(mode=0o600)
    logging.info('after rotation')
cli.validate_all_configs = check
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        archived = self.log.with_suffix(".log.1").read_text()
        current = self.log.read_text()
        self.assertIn("before rotation", archived)
        self.assertNotIn("after rotation", archived)
        self.assertIn("after rotation", current)
        self.assertNotIn("before rotation", current)
        self.assertEqual(archived + current, result.stdout)

    def test_external_lock_contention(self):
        """A maintenance lock blocks sync without changing the saved PID."""
        lock = self.directory / "syno_photos.flock"
        lock.write_text("1234")
        lock.chmod(0o600)
        with lock.open("rb") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.invoke(
                """
from _syno_photos import locks
locks.ROOT_UID = os.geteuid()
cli.ProcessLock = locks.ProcessLock
""",
                "sync",
                quiet=True,
            )
        self.assertEqual(result.returncode, 24, result.stderr)
        message = "The process lock is held by another operation."
        self.assertIn(message, result.stderr)
        self.assertIn(message, self.log.read_text())
        self.assertEqual(lock.read_text(), "1234")

    def test_upload_is_info(self):
        """Keep routine copies out of email."""
        result = self.invoke("""
def check():
    execution._log_upload_copy(dict(expected_destination=None, album='a',
        relative_path='b', expected_source=dict(sha256='abc')), 'b', 'c')
cli.validate_all_configs = check
""")
        self.assertEqual(result.returncode, 0)
        self.assertIn(" INFO  UPLOAD COPY:", result.stdout)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, self.log.read_text())

    def test_no_configs(self):
        """Avoid writing files on a dry run."""
        result = self.invoke("", "check", "--dry-run")
        self.assertEqual(result.returncode, 11)
        self.assertIn(" WARN  No album configurations found.", result.stderr)
        self.assertNotIn(" WARN  ", result.stdout)
        self.assertFalse(self.log.exists())

    def test_warning_priority_and_redirection(self):
        """Retain both warnings and the higher code."""
        result = self.invoke(
            """
def check():
    warn(ExitCode.WARN_CONFLICT_RESOLVED, 'first')
    warn(ExitCode.WARN_COPY_TEMP, 'second')
cli.validate_all_configs = check
""",
            quiet=True,
        )
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.returncode, 17)
        self.assertEqual(result.stderr.count(" WARN  "), 2)
        self.assertNotIn("INFO", result.stderr)
        self.assertIn(" INFO  Exit code: 17", self.log.read_text())

    def test_abort_overrides_warning(self):
        """Prefer an album failure over an empty configuration warning."""
        result = self.invoke("", "init", "--album", "missing", quiet=True)
        self.assertEqual(result.returncode, 23)
        self.assertIn(" WARN  ", result.stderr)
        self.assertIn(" ERROR ABORTED:", result.stderr)
        self.assertNotIn("INFO", result.stderr)

    def test_validation_preserves_manifest_error(self):
        """Preserve the specific cause through aggregate validation."""
        (self.albums / "a.json").write_text("{}")
        result = self.invoke("""
config.load_config = lambda path: dict(name='a', target='b')
def fail(cfg):
    raise SynoPhotosError('bad manifest', ExitCode.ERROR_MANIFEST)
config.load_validated_manifest = fail
""")
        self.assertEqual(result.returncode, 32)
        self.assertIn("bad manifest", result.stderr)

    def test_cleanup_error(self):
        """Detect a logged error without a propagated exception."""
        result = self.invoke("""
def check():
    from _syno_photos.locks import ProcessLock
    lock = ProcessLock()
    lock.fd = os.open(directory, os.O_RDONLY)
    with patch('fcntl.flock', side_effect=OSError('unlock failed')):
        lock.__exit__(None, None, None)
cli.validate_all_configs = check
""")
        self.assertEqual(result.returncode, 45)
        self.assertIn(" ERROR Could not release", result.stderr)

    def test_unclassified_logs(self):
        """Handle untagged diagnostics and align severity labels."""
        for level, code, label in [
            ("warning", 10, "WARN  "),
            ("critical", 90, "CRIT  "),
        ]:
            result = self.invoke(
                f"cli.validate_all_configs = lambda: logging.{level}('test')"
            )
            self.assertEqual(result.returncode, code)
            self.assertIn(label + "test", result.stderr)

    def test_argument_error(self):
        """Return the documented parser status."""
        self.assertEqual(self.invoke("", "init").returncode, 20)

    def test_rollback_failure(self):
        """Prioritize incomplete rollback over the initial failure."""
        result = self.invoke("""
def fail(*args, **kwargs):
    raise OSError('failure')
def check():
    workflows.build_sync_journal = lambda *a: {'state':'running'}
    workflows.stage_transaction_backups = workflows.set_journal_state = lambda *a: None
    workflows.execute_sync_operations = workflows.rollback_sync_journal = fail
    workflows._run_sync_transaction([], [], [])
cli.validate_all_configs = check
""")
        self.assertEqual(result.returncode, 44)
        self.assertIn("rollback is incomplete", result.stderr)

    def test_scheduler_guard(self):
        """Only a live init needs the DSM scheduler in this CLI fixture."""
        paths = json.loads(self.settings.read_text())
        paths.update(scheduler_task="Example")
        self.settings.write_text(json.dumps(paths))
        script = """
from _syno_photos import scheduler
sys.stdin = open(os.devnull, encoding="utf-8")
scheduler.get_task = lambda name: scheduler.Task(name, 42, True)
"""
        result = self.invoke(script, "init", "--album", "test")
        self.assertEqual(result.returncode, 25)
        self.assertIn("non-interactively", result.stderr)
        result = self.invoke(script, "init", "--album", "test", "--dry-run")
        self.assertEqual(result.returncode, 23)

    def test_scheduler_sync(self):
        """Check the sync command through the scheduler shell."""
        result = self.invoke(
            """
def sync(dry_run, full_check):
    logging.info('start')
    warn(ExitCode.WARN_JOURNAL_TEMP, 'stale journal')
    raise OSError('disk error')
cli.synchronize_all = sync
""",
            "sync",
            quiet=True,
        )
        self.assertEqual(result.returncode, 30)
        self.assertEqual(result.stdout, "")
        self.assertIn(" WARN  stale journal", result.stderr)
        self.assertIn(" ERROR ABORTED: disk error", result.stderr)
        self.assertNotIn("INFO", result.stderr)
        self.assertIn(" INFO  start", self.log.read_text())

    def test_explicit_settings(self):
        """Use the selected installation file before opening the log."""
        alternate = self.directory / "alternate.conf"
        self.settings.rename(alternate)
        result = self.invoke("", "--config", str(alternate), "check")
        self.assertEqual(result.returncode, 11, result.stderr)
        self.assertIn("No album configurations found", self.log.read_text())

    def test_missing_explicit_settings(self):
        """Never silently fall back when a selected path is missing."""
        result = self.invoke("", "--config", str(self.directory / "missing"))
        self.assertEqual(result.returncode, 22)
        self.assertIn("Cannot load settings", result.stderr)
        self.assertFalse(self.log.exists())

    def test_invalid_settings(self):
        """Reject invalid JSON before opening the application log."""
        self.settings.write_text("{")
        result = self.invoke("", "sync")
        self.assertEqual(result.returncode, 22)
        self.assertIn("Cannot load settings", result.stderr)
        self.assertFalse(self.log.exists())

    def test_missing_implicit_settings(self):
        """Missing installation settings stop all modes before logging to disk."""
        self.settings.unlink()
        for args in (("check",), ("sync", "--dry-run"), ("init", "--album", "test")):
            with self.subTest(args=args):
                result = self.invoke("", *args)
                self.assertEqual(result.returncode, 22, result.stderr)
                self.assertFalse(self.log.exists())

    def test_missing_log_directory(self):
        """Require the log directory without creating it, even on a dry run."""
        folder = self.directory / "missing"
        paths = json.loads(self.settings.read_text())
        paths["log_file"] = str(folder / "run.log")
        self.settings.write_text(json.dumps(paths))
        for args in (("check",), ("sync", "--dry-run")):
            result = self.invoke("", *args)
            self.assertEqual(result.returncode, 31, result.stderr)
            self.assertFalse(folder.exists())
