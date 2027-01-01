"""Opt-in DSM smoke test for the installer and CLI using synthetic data only."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _syno_photos import create, filesystem, rename, settings
from _syno_photos import local_quarantine as local
from _syno_photos.common import SynoPhotosError

BUILD = Path(__file__).resolve().parents[1]
VOLUME = Path("/volume1")


class NativeSetup(unittest.TestCase):
    """Run setup in new subdirectories of the dedicated DSM test roots."""

    def setUp(self):
        roots = [
            VOLUME / name
            for name in ("custom/test", "SynoPhotosTestA", "SynoPhotosTestB")
        ]
        if os.geteuid() != 0 or BUILD.parent != roots[0]:
            raise RuntimeError("Run as root from /volume1/custom/test/<test-build>.")
        if len({root.stat().st_dev for root in roots}) != 3:
            raise RuntimeError("Expected three different subvolumes.")
        self.admin, self.photos, self.projects = map(self.fresh, roots)
        self.config = self.admin / "settings.json"
        data = {
            "volume_root": str(VOLUME),
            "photos_root": str(self.photos.relative_to(VOLUME)),
            "project_root": str(self.projects.relative_to(VOLUME)),
            "run_dir": str((self.admin / "run").relative_to(VOLUME)),
            "manifest_dir": str(self.admin / "manifests"),
            "album_config_dir": str(self.admin / "albums"),
            "log_file": str(self.admin / "log" / "test.log"),
        }
        self.config.write_text(json.dumps(data), encoding="utf-8")
        self.config.chmod(0o600)
        self.paths = settings.load(self.config)
        self.previous = settings.current
        self.addCleanup(setattr, settings, "current", self.previous)
        settings.current = self.paths
        filesystem.validate_data_volume(self.photos, self.projects, self.admin)

    def fresh(self, root):
        """Keep cleanup confined to new, uniquely named directories."""
        if root.resolve(strict=True) != root:
            raise RuntimeError(f"Unexpected test root: {root}")
        # pylint: disable-next=consider-using-with
        temp = tempfile.TemporaryDirectory(prefix="syno-photos-setup-test-", dir=root)
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def invoke(self, script, *args, answers="", expected=0, automatic_config=True):
        """Run the actual entry point with explicit isolated settings."""
        env = os.environ.copy()
        env.pop("DRY_RUN", None)
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(BUILD / script),
                *(["--config", str(self.config)] if automatic_config else []),
                *args,
            ],
            cwd=BUILD,
            env=env,
            input=answers,
            capture_output=True,
            text=True,
            check=False,
        )
        print(script, args, result.stdout, result.stderr, flush=True)
        self.assertEqual(result.returncode, expected, result.stderr)
        return result.stderr

    def rename_fixture(self):
        """Initialize a synthetic album without any scheduler configuration."""
        source, target = self.initial_folders()
        (source / "source.jpg").write_bytes(b"synthetic")
        self.assertIsNone(self.paths.scheduler_task)
        self.invoke(
            "syno_photos.py", "create", answers="Sample\n\nProject\nOutput\n\n\nyes\n\n"
        )
        return (
            target,
            self.paths.album_config_dir / "Sample.json",
            self.paths.manifest_dir / "Sample.json",
        )

    def test_rename_round_trip(self):
        """Exercise numbered selection, ID selection and a native round trip."""
        target, album, manifest = self.rename_fixture()
        script = "syno_photos.py"
        new = self.photos / "Summer of '69"
        before = target.stat()
        image = (target / "source.jpg").stat()
        original = manifest.read_bytes()
        self.invoke(script, "rename", "--dry-run", answers="1\nSummer of '69\n")
        self.invoke(script, "rename", "--album", "Sample", answers="Summer of '69\n\n")
        self.assertFalse(new.exists())
        self.assertEqual(original, manifest.read_bytes())
        self.invoke(script, "rename", answers="1\nSummer of '69\ny\n")
        self.assertFalse(target.exists())
        self.assertTrue(os.path.samestat(before, new.stat()))
        self.assertTrue(os.path.samestat(image, (new / "source.jpg").stat()))
        self.assertEqual((new / "source.jpg").read_bytes(), b"synthetic")
        self.assertEqual(json.loads(album.read_bytes())["photos_target"], new.name)
        updated = json.loads(manifest.read_bytes())
        self.assertEqual(updated["album"], new.name)
        for key in ("files", "sources"):
            self.assertEqual(updated[key], json.loads(original)[key])
        self.assertEqual(manifest.with_suffix(".json.bak").read_bytes(), original)
        self.invoke(script, "check", "--dry-run")
        self.invoke(script, "sync", "--dry-run")
        self.invoke(script, "rename", "--album", "Sample", answers="Sample\ny\n")
        self.assertTrue(os.path.samestat(before, target.stat()))
        self.assertFalse(new.exists())
        self.assertFalse(self.paths.journal_file.exists())
        self.invoke(script, "check", "--dry-run")

    def test_rename_interruption(self):
        """Exit a child after publishing the configuration and recover via CLI."""
        target, album, manifest = self.rename_fixture()
        before = target.stat()
        originals = album.read_bytes(), manifest.read_bytes()
        script = "syno_photos.py"
        child = """
import os
import sys
from _syno_photos import cli, rename_transaction
persist = rename_transaction._persist
def interrupt(path, content):
    persist(path, content)
    if path.name == "Sample.json":
        os._exit(77)
rename_transaction._persist = interrupt
sys.exit(cli.main())
"""
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                child,
                "--config",
                str(self.config),
                "rename",
                "--album",
                "Sample",
            ],
            cwd=BUILD,
            env=dict(os.environ, DRY_RUN="0"),
            input="Moved\ny\n",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 77, result.stderr)
        self.assertTrue(self.paths.journal_file.is_file())
        self.assertTrue(os.path.samestat(before, (self.photos / "Moved").stat()))
        self.assertEqual(json.loads(album.read_bytes())["name"], "Moved")
        self.assertEqual(manifest.read_bytes(), originals[1])
        for command in (("sync",), ("init", "--album", "Sample")):
            self.invoke(script, *command, "--dry-run", expected=40)
        self.invoke(script, "rename", "--recover", "--dry-run")
        self.assertFalse(target.exists())
        self.invoke(script, "rename", "--recover", answers="yes\n")
        self.assertTrue(os.path.samestat(before, target.stat()))
        self.assertEqual((album.read_bytes(), manifest.read_bytes()), originals)
        self.assertFalse(self.paths.journal_file.exists())
        self.invoke(script, "sync", "--dry-run")

    def test_rename_collision(self):
        """Verify native no-replace when a target appears after validation."""
        target, album, manifest = self.rename_fixture()
        before = album.read_bytes(), manifest.read_bytes()
        other = self.photos / "Occupied"
        move = filesystem.rename_noreplace_at

        occupied = []

        def collide(*args):
            other.mkdir()
            occupied.append(other.stat())
            try:
                move(*args)
            except FileExistsError:
                raise
            except OSError as exc:
                self.fail(f"Expected EEXIST, got {exc}")

        with patch.object(filesystem, "rename_noreplace_at", collide), patch(
            "builtins.input", side_effect=["Occupied", "yes"]
        ), self.assertRaises(SynoPhotosError):
            rename.rename_album("Sample", False, False, self.config)
        self.assertTrue(target.is_dir())
        self.assertTrue(os.path.samestat(occupied[0], other.stat()))
        self.assertEqual((album.read_bytes(), manifest.read_bytes()), before)
        self.assertTrue(self.paths.journal_file.exists())
        other.rename(self.photos / "MovedAside")
        self.invoke("syno_photos.py", "rename", "--recover", answers="yes\n")
        self.assertFalse(self.paths.journal_file.exists())
        self.assertTrue(
            os.path.samestat(occupied[0], (self.photos / "MovedAside").stat())
        )

    def test_interactive_setup(self):
        """Install into fresh test roots, then reuse the generated settings."""
        script = "setup_syno_photos.py"
        base = self.admin / "Interactive setup"
        output = base / "etc/syno_photos.json"
        answers = (
            "\n".join(
                [
                    "/volume1",
                    str(base),
                    str(self.projects.relative_to(VOLUME)),
                    str(self.photos.relative_to(VOLUME)),
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                ]
            )
            + "\n"
        )
        self.invoke(
            script,
            "--interactive",
            "--dry-run",
            automatic_config=False,
            answers=answers,
        )
        self.assertFalse(base.exists())
        self.invoke(
            script, "--interactive", automatic_config=False, answers=answers + "\n"
        )
        self.assertFalse(base.exists())
        for root in (self.projects, self.photos):
            self.assertFalse((root / local.NAME).exists())
        self.invoke(
            script, "--interactive", automatic_config=False, answers=answers + "yes\n"
        )
        paths = settings.load(output)
        self.assertEqual(paths.project_root, self.projects)
        self.assertEqual(paths.photos_root, self.photos)
        self.assertEqual(paths.run_dir, base / "run")
        self.assertIsNone(paths.scheduler_task)
        self.assertEqual(paths.verification, settings.Verification("adaptive", 24))
        self.assertFalse(paths.cache_dir.exists())
        self.assertFalse(paths.log_file.exists())
        for path in (
            output.parent,
            *settings.administrative_directories(paths),
            output,
        ):
            info = path.lstat()
            self.assertEqual((info.st_uid, info.st_gid), (0, 0))
            self.assertEqual(info.st_mode & 0o7777, 0o600 if path == output else 0o700)
        for root in (self.projects, self.photos):
            self.assertTrue(local.provision(root))
        self.config = output
        saved = output.read_bytes()
        self.invoke(script, "--interactive", expected=22)
        self.invoke(script)
        self.assertEqual(output.read_bytes(), saved)
        self.invoke("syno_photos.py", "check", "--dry-run", expected=11)

    def test_shared_logs(self):
        """Verify Linux mode on DSM without touching the actual shared log path."""
        directory = self.paths.log_file.parent
        directory.mkdir()
        directory.chmod(0o755)
        other = directory / "other.log"
        other.write_bytes(b"keep")
        before = directory.stat()
        for args in (("--dry-run",), (), ()):
            self.invoke("setup_syno_photos.py", *args)
            self.assertEqual(directory.stat().st_ctime_ns, before.st_ctime_ns)
            self.assertEqual(directory.stat().st_mode & 0o7777, 0o755)
            self.assertEqual(other.read_bytes(), b"keep")
            self.assertFalse(self.paths.log_file.exists())

    def test_create(self):
        """Exercise interactive setup with real DSM ACL inheritance."""
        self.invoke("setup_syno_photos.py")
        source = self.projects / "Project" / "Output"
        source.mkdir(parents=True)
        (source / "test.jpg").write_bytes(b"synthetic")
        answers = "Summer of '69\n\nMissing\nProject\nOutput\n\n\n"
        script = "syno_photos.py"
        self.invoke(script, "create", "--dry-run", answers=answers)
        target = self.photos / "Summer of '69"
        upload = source.parent / "Uploads"
        config = self.paths.album_config_dir / "Summerof69.json"
        for path in (target, upload, config):
            self.assertFalse(path.exists())
        self.invoke(script, "create", answers=answers + "yes\nno\n")
        self.assertTrue(upload.is_dir())
        self.assertTrue(target.is_dir())
        album = json.loads(config.read_text(encoding="utf-8"))
        self.assertEqual(album["name"], target.name)
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertFalse(list(self.paths.manifest_dir.iterdir()))
        self.invoke(script, "init", "--album", "Summerof69")
        manifest = self.paths.manifest_dir / config.name
        sources = json.loads(manifest.read_text(encoding="utf-8"))["sources"]
        self.assertEqual(sources["primary"]["project"], str(source.parent))
        self.assertEqual(sources["primary"]["path"], str(source))
        self.assertEqual(sources["upload"]["path"], str(upload))
        self.invoke(script, "check")
        self.assertEqual((target / "test.jpg").read_bytes(), b"synthetic")

    def initial_folders(self):
        """Create a synthetic source and an existing Photos folder."""
        self.invoke("setup_syno_photos.py")
        source = self.projects / "Project/Output"
        source.mkdir(parents=True)
        target = self.photos / "Sample"
        target.mkdir()
        return source, target

    def test_interactive_init(self):
        """Check both reflink directions and an existing identical file."""
        source, target = self.initial_folders()
        (source / "source.jpg").write_bytes(b"source")
        (target / "photo.jpg").write_bytes(b"photo")
        for folder in (source, target):
            (folder / "same.jpg").write_bytes(b"same")
        self.invoke(
            "syno_photos.py",
            "create",
            answers="Sample\n\nProject\nOutput\n\n\nyes\n\n",
        )
        self.assertEqual((target / "source.jpg").read_bytes(), b"source")
        self.assertEqual((source.parent / "Uploads/photo.jpg").read_bytes(), b"photo")
        manifest = self.paths.manifest_dir / "Sample.json"
        self.assertEqual(
            len(json.loads(manifest.read_text(encoding="utf-8"))["files"]), 3
        )
        self.assertFalse(self.paths.journal_file.exists())
        self.invoke("syno_photos.py", "check")

    def test_empty_init(self):
        """Sync an empty album and accept a first upload with no source files."""
        source, target = self.initial_folders()
        self.invoke(
            "syno_photos.py",
            "create",
            answers="Sample\n\nProject\nOutput\n\n\nyes\n\n",
        )
        manifest = self.paths.manifest_dir / "Sample.json"
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))["files"], {})
        self.invoke("syno_photos.py", "check")

        self.invoke("syno_photos.py", "sync", "--dry-run")
        self.invoke("syno_photos.py", "sync")
        (target / "first.jpg").write_bytes(b"first")
        self.invoke("syno_photos.py", "sync")
        self.assertEqual((source.parent / "Uploads/first.jpg").read_bytes(), b"first")
        files = json.loads(manifest.read_text(encoding="utf-8"))["files"]
        self.assertEqual(files["first.jpg"]["source_id"], "upload")
        self.invoke("syno_photos.py", "sync", "--dry-run")

    def test_conflict(self):
        """Retain the configuration but do not copy on preview failure."""
        source, target = self.initial_folders()
        (source / "test.jpg").write_bytes(b"one")
        (target / "test.jpg").write_bytes(b"two")
        error = self.invoke(
            "syno_photos.py",
            "create",
            answers="Sample\n\nProject\nOutput\n\n\nyes\n",
            expected=34,
        )
        self.assertIn("Initial content conflict", error)
        self.assertTrue((self.paths.album_config_dir / "Sample.json").exists())
        self.assertEqual((target / "test.jpg").read_bytes(), b"two")
        self.assertEqual((source / "test.jpg").read_bytes(), b"one")
        self.assertFalse(list(self.paths.manifest_dir.iterdir()))
        self.assertFalse(self.paths.journal_file.exists())

    def test_reconfirm(self):
        """Change a real source during confirmation, replacing only terminal input."""
        source, target = self.initial_folders()
        media = source / "test.jpg"
        media.write_bytes(b"before")
        answers = iter(["Sample", "", "Project", "Output", "", "", "yes"])
        prompts = []

        def answer(prompt):
            if "Initialize" not in prompt:
                return next(answers)
            prompts.append(prompt)
            self.assertLessEqual(len(prompts), 2)
            self.assertFalse((target / media.name).exists())
            if len(prompts) == 1:
                media.write_bytes(b"after")
            return "yes"

        with patch("builtins.input", side_effect=answer):
            create.create_album(False)
        self.assertEqual(len(prompts), 2)
        self.assertEqual((target / media.name).read_bytes(), b"after")
        self.invoke("syno_photos.py", "check")

    def test_overlap(self):
        """Refuse nested sources across albums before any media changes."""
        self.invoke("setup_syno_photos.py")
        script = "syno_photos.py"
        nested = self.projects / "Project/Output/Selected"
        nested.mkdir(parents=True)
        (nested / "sample.jpg").write_bytes(b"synthetic")
        self.invoke(script, "create", answers="First\n\nProject\nOutput\n\n\nyes\nno\n")
        target = self.photos / "Second"
        upload = self.projects / "Project/Incoming"
        album = self.paths.album_config_dir / "Second.json"
        answers = "Second\n\nProject\nOutput/Selected\nIncoming\n\nyes\n"
        for flags in (("--dry-run",), ()):
            error = self.invoke(script, "create", *flags, answers=answers, expected=31)
            self.assertIn("Overlapping directories", error)
            for path in (target, upload, album):
                self.assertFalse(path.exists())

        target.mkdir()
        upload.mkdir()
        first = album.with_name("First.json")
        data = json.loads(first.read_text(encoding="utf-8"))
        data.update(name="Second", photos_target="Second")
        data["primary"].update(
            source_folder="Output/Selected", upload_folder="Incoming"
        )
        album.write_text(json.dumps(data), encoding="utf-8")
        album.chmod(0o600)
        for flags in (("--dry-run",), ()):
            error = self.invoke(
                script, "init", "--album", "Second", *flags, expected=31
            )
            self.assertIn("Overlapping directories", error)
            self.assertFalse((target / "sample.jpg").exists())
            self.assertFalse(list(self.paths.manifest_dir.iterdir()))
            self.assertFalse(self.paths.journal_file.exists())

    def test_setup(self):
        """Dry run, install, repeat, then initialize and synchronize one album."""
        installer = "setup_syno_photos.py"
        self.invoke(installer, "--dry-run")
        self.assertEqual(list(self.admin.iterdir()), [self.config])
        for root in (self.photos, self.projects):
            self.assertFalse(list(root.iterdir()))
        self.invoke(installer)
        dirs = list(settings.administrative_directories(self.paths))
        for root in (self.photos, self.projects):
            self.assertTrue(local.provision(root))
            dirs.append(root / local.NAME)
        before = [folder.stat() for folder in dirs]
        self.invoke(installer)
        for folder, info in zip(dirs, before):
            self.assertTrue(os.path.samestat(folder.stat(), info))
            self.assertEqual(folder.stat().st_ctime_ns, info.st_ctime_ns)
            self.assertFalse(list(folder.iterdir()))
        target = self.photos / "Album"
        source = self.projects / "Project" / "Output"
        for folder in (target, source, source.parent / "Uploads"):
            folder.mkdir(parents=True)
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
        config = self.paths.album_config_dir / "album.json"
        config.write_text(json.dumps(album), encoding="utf-8")
        config.chmod(0o600)
        (source / "test.jpg").write_bytes(b"synthetic")
        self.invoke("syno_photos.py", "init", "--album", "album")
        self.invoke("syno_photos.py", "check")
        self.invoke("syno_photos.py", "sync")
        self.assertEqual((target / "test.jpg").read_bytes(), b"synthetic")
        self.assertFalse(self.paths.journal_file.exists())
        self.assertTrue(self.paths.log_file.is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
