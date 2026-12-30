"""Offline wiki exporter tests. No Git executable or live wiki required."""

import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from tools import export_wiki as wiki


def pages(home):
    """Provide a synthetic copy of the expected page set."""
    result = {n + ".md": "# Heading!\n" for group in wiki.MENU.values() for n in group}
    result["Home.md"] = home
    return result


class RenderingTests(unittest.TestCase):
    """Check page structure and the supported Markdown subset."""

    def test_links(self):
        """Keep local anchors and use the published URLs for other files."""
        text = "# Here\n[a](Albums.md#heading) [b](#here) [c](../LICENSE#terms)"
        result = wiki.render(pages(text), lambda name: name == "LICENSE")
        self.assertEqual(
            result["Home.md"],
            f"# Here\n[a]({wiki.WIKI}Albums#heading) [b](#here) "
            f"[c]({wiki.BLOB}LICENSE#terms)",
        )

    def test_literal_examples(self):
        """Ignore inline and fenced examples and preserve parentheses in URLs."""
        text = (
            "`[a](unused)` [b](https://example.org/a(b))\n"
            "~~~md\n[x](missing)\n~~~\n```\n# Ignored\n```\n"
        )
        self.assertEqual(wiki.render(pages(text), bool)["Home.md"], text)
        self.assertFalse(wiki.anchors(text))

    def test_anchors(self):
        """Handle repeated headings with punctuation."""
        text = "# What's new?\n## What's new?\n"
        self.assertEqual(wiki.anchors(text), {"whats-new", "whats-new-1"})

    def test_invalid_links(self):
        """Reject unknown pages, anchors, missing files and escaping paths."""
        for url in (
            "Other.md",
            "Home.md#unknown",
            "../missing",
            "../../outside",
            "../a/../LICENSE",
            "/tmp/file",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                wiki.render(pages(f"[x]({url})"), lambda name: name != "missing")

    def test_sidebar(self):
        """Generate navigation once and reject mismatches in either direction."""
        source = pages("# Hello")
        result = wiki.render(source, bool)
        for name in source:
            self.assertEqual(
                result["_Sidebar.md"].count(f"]({wiki.WIKI}{name[:-3]})"), 1
            )
        self.assertIn(wiki.BLOB + "LICENSE", result["_Footer.md"])
        for name in ("Home.md", "Extra.md"):
            invalid = source.copy()
            if name in invalid:
                del invalid[name]
            else:
                invalid[name] = ""
            with self.assertRaises(ValueError):
                wiki.render(invalid, bool)


class ExportTests(unittest.TestCase):
    """Exercise the CLI in isolated directories with simulated Git metadata."""

    status = ""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        self.source = Path(tmp).resolve() / "project copy"
        self.dest = self.source.parent / "wiki clone"
        self.dest.mkdir()
        (self.source / "wiki").mkdir(parents=True)
        self.pages = pages("# Home\n")
        self.tracked = set()
        self.branch = "master"
        self.remote = wiki.WEB + ".wiki.git"
        for name, text in self.pages.items():
            (self.source / "wiki" / name).write_text(text, encoding="utf-8")
        source = patch.object(wiki, "SOURCE", self.source)
        source.start()
        self.addCleanup(source.stop)
        git = patch.object(wiki, "git", side_effect=self.read_git)
        self.git = git.start()
        self.addCleanup(git.stop)

    def read_git(self, folder, *args):
        """Limit simulated operations to the expected read-only commands."""
        if args[0] == "rev-parse":
            if args[1] == "--show-toplevel":
                return str(folder)
            self.assertIn(args[-1], ("refs/heads/main", "refs/heads/release/test"))
            return "abc"
        if args[0] == "show":
            return self.pages[args[-1].split("abc:wiki/")[1]]
        return {
            "ls-tree": "\0".join("wiki/" + n for n in self.pages),
            "remote": (
                self.remote
                if folder == self.dest
                else "git@github.com:a-vogel/syno_photos.git"
            ),
            "branch": self.branch,
            "ls-files": "\0".join(self.tracked),
            "status": self.status,
        }[args[0]]

    def invoke(self, *args, error=0):
        """Capture command output and confirm exit status."""
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            if error:
                with self.assertRaises(SystemExit) as caught:
                    wiki.main(list(args))
                self.assertEqual(caught.exception.code, error)
            else:
                wiki.main(list(args))

    def export(self, error=0):
        """Use a non-default directory containing a space."""
        self.invoke("--write", "--wiki-dir", str(self.dest), error=error)

    def test_validate(self):
        """Validate working edits without invoking Git."""
        self.invoke("--validate")
        (self.source / "wiki/Home.md").write_text("[x](bad)", encoding="utf-8")
        self.invoke("--validate", error=1)
        self.git.assert_not_called()

    def test_preview(self):
        """Preview a release even when there is no sibling wiki clone."""
        self.invoke("--preview", "release/test")
        self.invoke("--preview", "release/test", "--wiki-dir", str(self.dest))
        self.assertFalse(list(self.dest.iterdir()))

    def test_modes(self):
        """Require one explicit, unambiguous operation."""
        self.invoke(error=2)
        self.invoke("--write", "--preview", "release/test", error=2)
        self.invoke("--write", "--wiki-dir", str(self.source), error=1)

    def test_round_trip(self):
        """Use committed content and leave identical pages untouched."""
        (self.source / "wiki/Home.md").write_text("local edits", encoding="utf-8")
        check = ("--check", "--wiki-dir", str(self.dest))
        self.invoke(*check, error=1)
        self.export()
        self.tracked = {p.name for p in self.dest.iterdir()}
        self.assertEqual((self.dest / "Home.md").read_bytes(), b"# Home\n")
        self.invoke(*check)
        with patch.object(wiki, "atomic_write") as writer:
            self.export()
            writer.assert_not_called()

    def test_guards(self):
        """Reject wrong origins, branches, obsolete pages and dirty clones."""
        for field, value in (
            ("remote", wiki.WEB),
            ("branch", "dev"),
            ("tracked", {"Old.md"}),
            ("status", " M Home.md"),
        ):
            with self.subTest(field=field), patch.object(self, field, value):
                self.export(error=1)
                self.assertFalse(list(self.dest.iterdir()))

    def test_path_collision(self):
        """Check all targets before writing any file."""
        footer = self.dest / "_Footer.md"
        footer.write_bytes(b"private")
        self.export(error=1)
        self.assertEqual(footer.read_bytes(), b"private")
        footer.unlink()
        footer.symlink_to(self.source / "outside")
        self.tracked.add(footer.name)
        self.export(error=1)
        self.assertEqual(list(self.dest.iterdir()), [footer])

    def test_replace_failure(self):
        """An interrupted replacement preserves the previous page."""
        page = self.dest / "Home.md"
        page.write_bytes(b"old")
        with patch.object(wiki.os, "replace", side_effect=OSError), self.assertRaises(
            OSError
        ):
            wiki.atomic_write(page, b"new")
        self.assertEqual(page.read_bytes(), b"old")
        self.assertEqual(list(self.dest.iterdir()), [page])
