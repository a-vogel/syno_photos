"""Verify installation settings independently of DSM."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from _syno_photos import config, filesystem, manifests, settings
from _syno_photos.common import SynoPhotosError
from _syno_photos.exit_codes import ExitCode


class SettingsTests(unittest.TestCase):
    """Check installation paths and invalid settings files."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.path = self.root / "settings.json"
        template = Path(__file__).resolve().parents[1] / "syno_photos.json"
        self.data = json.loads(template.read_text(encoding="utf-8"))
        self.path.touch(mode=0o600)
        self.path.write_text(json.dumps(self.data))
        self.template = settings.load(self.path)

    def test_template(self):
        """Use the installed file as the sole source of data paths."""
        self.assertEqual(
            self.template.verification, settings.Verification("adaptive", 24)
        )
        with patch.object(settings, "DEFAULT_CONFIG", self.path):
            self.assertEqual(settings.load().project_root, Path("/volume1/Projects"))

    def test_scheduler_settings(self):
        """The name alone opts in. Legacy installations and null skip checks."""
        self.assertIsNone(self.data.pop("scheduler_task"))
        self.path.write_text(json.dumps(self.data))
        self.assertEqual(settings.load(self.path), self.template)
        self.data["scheduler_task"] = "Example"
        self.path.write_text(json.dumps(self.data))
        self.assertEqual(
            settings.load(self.path), replace(self.template, scheduler_task="Example")
        )

    def test_invalid_scheduler(self):
        """Reject invalid names and obsolete settings instead of ignoring them."""
        for name in ("", " ", "A\nB", False, 1, [], {}):
            self.data["scheduler_task"] = name
            self.path.write_text(json.dumps(self.data))
            with self.assertRaises(SynoPhotosError) as error:
                settings.load(self.path)
            self.assertEqual(error.exception.code, ExitCode.ERROR_CONFIG)
        self.data.update(scheduler_task="Example", scheduler_manage=False)
        self.path.write_text(json.dumps(self.data))
        with self.assertRaises(SynoPhotosError) as error:
            settings.load(self.path)
        self.assertEqual(error.exception.code, ExitCode.ERROR_CONFIG)

    def test_unknown_layout(self):
        """An explicit file is required outside the installed layout."""
        self.assertIsNone(settings.default_config(self.root / "settings.py"))
        with patch.object(settings, "DEFAULT_CONFIG", None):
            with self.assertRaises(SynoPhotosError) as error:
                settings.load()
            self.assertEqual(error.exception.code, ExitCode.ERROR_CONFIG)
            self.assertEqual(settings.load(self.path), self.template)

    def test_album_examples(self):
        """Resolve the published album examples against the installation template."""
        examples = Path(__file__).resolve().parents[1] / "examples"
        template = self.template
        paths = replace(
            template,
            project_root=self.root
            / template.project_root.relative_to(template.volume_root),
            photos_root=self.root
            / template.photos_root.relative_to(template.volume_root),
        )
        cases = (
            ("single-source", "Music/Summer of '69", "Summer", ["Output"]),
            (
                "multiple-sources",
                "Festival",
                "Festival",
                ["Day01/Online", "Day02/Online", "Day03/Online"],
            ),
        )
        with patch.object(settings, "current", paths), patch.object(
            filesystem, "_btrfs_fsid", return_value=b"a"
        ):
            for filename, target, project, folders in cases:
                with self.subTest(example=filename):
                    base = paths.project_root / "Photography" / project
                    sources = [base / folder for folder in folders]
                    destination = paths.photos_root / target
                    for directory in [destination, base / "Uploads", *sources]:
                        directory.mkdir(parents=True)
                    album = config.load_config(examples / f"{filename}.json")
                    self.assertEqual(album["name"], destination.name)
                    self.assertEqual(album["target"], destination)
                    self.assertEqual(album["sources"][0]["upload"], base / "Uploads")
                    self.assertEqual(
                        [item["source"] for item in album["sources"]], sources
                    )

    def test_relocated_paths(self):
        """Apply new roots to validation, manifests, lock and journal."""
        data = dict(self.data, volume_root="/volume2", log_file="/volume3/custom.log")
        self.path.write_text(json.dumps(data))
        paths = settings.load(self.path)
        self.assertEqual(paths.log_file, Path("/volume3/custom.log"))
        self.assertEqual(paths.project_root, Path("/volume2/Projects"))
        self.assertEqual(paths.photos_root, Path("/volume2/photo"))
        self.assertEqual(paths.manifest_dir, Path(data["manifest_dir"]))
        run = Path("/volume2/custom/run")
        self.assertEqual(paths.lock_file, run / "syno_photos.flock")
        self.assertEqual(paths.journal_file, run / "syno_photos.journal.json")

    def test_installation_layout(self):
        """Locate the implicit file relative to the installed modules."""
        module = "/volume3/custom/scripts/sbin/_syno_photos/settings.py"
        self.assertEqual(
            settings.default_config(module),
            Path("/volume3/custom/etc/syno_photos.json"),
        )

    def test_album_paths(self):
        """Require relative album paths and retain resolved manifest paths."""
        paths = replace(
            self.template,
            volume_root=self.root,
            project_root=self.root / "share",
            photos_root=self.root / "photos",
            manifest_dir=self.root / "manifests",
        )
        project = paths.project_root / "work"
        album = paths.photos_root / "album"
        for directory in (
            project / "source",
            project / "uploads",
            project / "extra",
            album,
        ):
            directory.mkdir(parents=True)
        data = {
            "version": 1,
            "name": "Example",
            "photos_target": "album",
            "primary": {
                "project": "work",
                "source_folder": "source",
                "upload_folder": "uploads",
            },
            "secondary": [{"project": "work", "source_folder": "extra"}],
        }
        self.path.write_text(json.dumps(data))
        with patch.object(settings, "current", paths), patch.object(
            filesystem, "_btrfs_fsid", return_value=b"a"
        ):
            relative = config.load_config(self.path)
            self.assertEqual(relative["target"], album)
            self.assertEqual(relative["sources"][1]["source"], project / "extra")
            self.assert_absolute_manifest_paths(relative, project)
            for spec, field, absolute in (
                (data, "photos_target", album),
                (data["primary"], "project", project),
                (data["secondary"][0], "project", project),
            ):
                with self.subTest(field=field, spec=spec):
                    original = spec[field]
                    spec[field] = str(absolute)
                    self.path.write_text(json.dumps(data))
                    with self.assertRaisesRegex(
                        SynoPhotosError, "Absolute paths"
                    ) as error:
                        config.load_config(self.path)
                    self.assertEqual(error.exception.code, ExitCode.ERROR_DIRECTORY)
                    spec[field] = original
            self.assertEqual(
                manifests.get_manifest_path(relative),
                paths.manifest_dir / "settings.json",
            )
            for invalid in ("../share/work", str(project), "."):
                with self.assertRaises(SynoPhotosError):
                    filesystem.checked_photos_target(invalid)

    def assert_absolute_manifest_paths(self, relative, project):
        """Keep absolute manifest metadata for all sources after resolving paths."""
        manifest = manifests.create_empty_manifest(relative)
        for key, folder in (
            ("primary", "source"),
            ("upload", "uploads"),
            ("secondary_001", "extra"),
        ):
            entry = manifest["sources"][key]
            self.assertEqual(entry["project"], str(project))
            self.assertEqual(entry["path"], str(project / folder))
        manifests.validate_manifest_candidate(relative, manifest)

    def test_filesystem_identity(self):
        """Reject foreign mounts even with a common path prefix."""

        def read_info(_fd, request, buffer):
            self.assertEqual(request, 0x8400941F)
            buffer[16:32] = next(ids)

        ids = iter([b"a" * 16, b"a" * 16, b"b" * 16])
        with patch.object(
            settings, "current", replace(self.template, volume_root=self.root)
        ), patch.object(filesystem.fcntl, "ioctl", side_effect=read_info):
            with self.assertRaises(SynoPhotosError) as error:
                filesystem.validate_data_volume(self.root, self.root)
            self.assertEqual(error.exception.code, ExitCode.ERROR_DIRECTORY)
            self.assertIn("same Btrfs", str(error.exception))

    def test_unavailable_filesystem_info(self):
        """Stop when the kernel cannot confirm the filesystem identity."""
        paths = replace(self.template, volume_root=self.root)
        with patch.object(settings, "current", paths), patch.object(
            filesystem.fcntl, "ioctl", side_effect=OSError("unsupported")
        ):
            with self.assertRaises(SynoPhotosError) as error:
                filesystem.validate_data_volume(self.root)
            self.assertEqual(error.exception.code, ExitCode.ERROR_DIRECTORY)
            self.assertIn("Cannot verify Btrfs", str(error.exception))

    def test_invalid_paths(self):
        """Reject typos, unsafe roots and ambiguous configuration."""
        for data in (
            {},
            dict(self.data, typo="bad"),
            dict(self.data, volume_root="/volumeX"),
            dict(self.data, volume_root="/volume1/subdir"),
            dict(self.data, run_dir="/volume3/custom/run"),
            dict(self.data, project_root="/volume1/Projects"),
            dict(self.data, photos_root="."),
            dict(self.data, album_config_dir="relative"),
            dict(self.data, run_dir="../run"),
            dict(self.data, project_root="/"),
            dict(self.data, photos_root="/data/../photo"),
            dict(self.data, log_file=None),
        ):
            with self.subTest(data=data):
                self.path.write_text(json.dumps(data))
                with self.assertRaises(SynoPhotosError) as error:
                    settings.load(self.path)
                self.assertEqual(error.exception.code, ExitCode.ERROR_CONFIG)

    def test_file_protection(self):
        """Reject links and files with unsafe permissions."""
        self.path.write_text(json.dumps(self.data))
        link = self.root / "link"
        link.symlink_to(self.path)
        with self.assertRaises(SynoPhotosError):
            settings.load(link)
        self.path.chmod(0o666)
        with self.assertRaises(SynoPhotosError):
            settings.load(self.path)
