"""Validate wiki sources or export committed main to a local wiki clone."""

import argparse
import os
import re
import subprocess
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
WEB = "https://github.com/a-vogel/syno_photos"
WIKI = WEB + "/wiki/"
BLOB = WEB + "/blob/main/"
MENU = {
    "Getting started": [
        "Installation",
        "Configuration",
        "Command-line-reference",
        "Dry-run",
        "Albums",
    ],
    "Operation": [
        "Synchronization",
        "Renaming-albums",
        "Scheduling",
        "Exit-codes",
        "Recovery",
    ],
    "Development": ["Development"],
}
LABELS = {
    "Command-line-reference": "Command line reference",
    "Renaming-albums": "Renaming albums",
    "Dry-run": "Dry run",
    "Exit-codes": "Exit codes",
    "Development": "Development and testing",
    "Scheduling": "Scheduling and logging",
}


# The project uses inline links, ATX headings and fenced code blocks.
TOKEN = re.compile(
    r"(?P<ticks>`+).*?(?P=ticks)|\]\((?P<url>(?:[^()\n]|\([^()\n]*\))+)\)"
)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def require(condition, message):
    """Stop before publishing an incomplete or unsafe export."""
    if not condition:
        raise ValueError(message)


def git(folder, *args):
    """Read Git metadata without refreshing the index."""
    result = subprocess.run(
        ["git", "--no-optional-locks", *args],
        cwd=folder,
        check=False,
        capture_output=True,
        encoding="utf-8",
    )
    require(
        result.returncode == 0,
        f"{folder}: git {args[0]} failed: {result.stderr.strip()}",
    )
    return result.stdout


def working_sources():
    """Load local Markdown, including edits and new pages, without Git."""
    folder = SOURCE / "wiki"
    require(not folder.is_symlink(), "Unexpected wiki symlink")
    pages = {}
    for path in folder.rglob("*.md"):
        require(path.is_file() and not path.is_symlink(), f"Invalid page: {path}")
        pages[path.relative_to(folder).as_posix()] = path.read_text(encoding="utf-8")
    return pages


def committed_sources(branch):
    """Read pages and repository link targets from the same commit."""
    commit = git(SOURCE, "rev-parse", "--verify", "refs/heads/" + branch).strip()
    print("Source", branch, commit)
    files = set(git(SOURCE, "ls-tree", "-r", "-z", "--name-only", commit).split("\0"))
    pages = {
        name[5:]: git(SOURCE, "show", commit + ":" + name)
        for name in files
        if name.startswith("wiki/") and name.endswith(".md")
    }
    return pages, files.__contains__


def lines(text):
    """Yield each line with a flag indicating fenced code."""
    fence = ""
    for line in text.splitlines(keepends=True):
        match = FENCE.match(line)
        if fence:
            yield line, True
            if match and match[1].startswith(fence) and not line[match.end() :].strip():
                fence = ""
        elif match:
            fence = match[1]
            yield line, True
        else:
            yield line, False
    require(not fence, "Unclosed Markdown code fence")


def anchors(text):
    """Generate heading IDs including numbered duplicates."""
    used = set()
    for line, code in lines(text):
        heading = re.match(r"^#{1,6} +(.+)", line)
        if code or not heading:
            continue
        base = re.sub(r"[^\w -]", "", heading[1].strip().lower()).replace(" ", "-")
        slug = base
        number = 0
        while slug in used:
            number += 1
            slug = f"{base}-{number}"
        used.add(slug)
    return used


def convert(url, current, headings, exists):
    """Resolve links to pages, local sections and repository files."""
    if url.startswith("https://"):
        return url
    path, sep, anchor = url.partition("#")
    if path.startswith("../"):
        name = path[3:]
        require(
            all(p not in ("", ".", "..") for p in name.split("/"))
            and "\\" not in name
            and exists(name),
            f"{current}: invalid repository link {url}",
        )
        return BLOB + url[3:]
    target = path or current
    require(target in headings, f"{current}: unknown page {target}")
    require(not sep or anchor in headings[target], f"{current}: unknown anchor {url}")
    return WIKI + path[:-3] + sep + anchor if path else url


def render(pages, exists):
    """Build and validate the entire wiki before modifying any file."""
    expected = {"Home.md"} | {n + ".md" for group in MENU.values() for n in group}
    require(
        set(pages) == expected,
        f"Review sidebar and pages: {sorted(set(pages) ^ expected)}",
    )
    headings = {name: anchors(text) for name, text in pages.items()}
    result = {}
    for current, text in sorted(pages.items()):

        def replace(match, page=current):
            if match["ticks"]:
                return match[0]
            return "](" + convert(match["url"], page, headings, exists) + ")"

        result[current] = "".join(
            line if code else TOKEN.sub(replace, line) for line, code in lines(text)
        )
    sidebar = ["**[syno_photos](" + WIKI + "Home)**"]
    for title, names in MENU.items():
        sidebar.extend(["", "**" + title + "**", ""])
        sidebar.extend(f"- [{LABELS.get(n, n)}]({WIKI}{n})" for n in names)
    sidebar += [
        f"- [Source code]({WEB})",
        f"- [Releases]({WEB}/releases)",
        f"- [Issues]({WEB}/issues)",
    ]
    result["_Sidebar.md"] = "\n".join(sidebar) + "\n"
    result["_Footer.md"] = (
        f"[Repository]({WEB}) · [Releases]({WEB}/releases) · "
        f"[Changelog]({BLOB}CHANGELOG.md) · [MIT license]({BLOB}LICENSE) · "
        f"[Documentation source]({WEB}/tree/main/wiki)\n"
    )
    return result


def verify_clone(folder, suffix):
    """Accept only the project's SSH or HTTPS origin at a clone root."""
    require(
        not folder.is_symlink()
        and Path(git(folder, "rev-parse", "--show-toplevel").strip())
        == folder.resolve(),
        f"Unexpected clone root: {folder}",
    )
    remote = git(folder, "remote", "get-url", "origin").strip()
    expected = WEB + suffix
    require(
        remote
        in (
            expected,
            expected + ".git",
            expected.replace("https://github.com/", "git@github.com:") + ".git",
        ),
        f"Unexpected origin: {folder}",
    )


def atomic_write(path, data):
    """Replace a single page using a temporary file on the same filesystem."""
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def compare(folder, result, write=False):
    """Report differences, refusing unsafe writes and obsolete pages."""
    verify_clone(folder, ".wiki")
    require(
        git(folder, "branch", "--show-current").strip() == "master", "Wrong wiki branch"
    )
    tracked = set(git(folder, "ls-files", "-z").split("\0"))
    extra = sorted(n for n in tracked if n.endswith(".md") and n not in result)
    require(not extra, f"Review obsolete wiki pages: {extra}")
    changed = {}
    for name, content in result.items():
        path = folder / name
        require(not path.is_symlink(), f"Unexpected symlink: {path}")
        if path.exists():
            require(name in tracked and path.is_file(), f"Unexpected file: {path}")
            if path.read_bytes() == content.encode():
                continue
        changed[path] = content.encode()
    print("Differences:", [p.name for p in changed])
    if write:
        require(
            not git(folder, "status", "--porcelain", "-uall"),
            "Review local wiki changes first",
        )
        for path, data in changed.items():
            atomic_write(path, data)
    return bool(changed)


def run(args):
    """Keep local validation independent of both Git and the wiki clone."""
    if args.validate:
        render(working_sources(), lambda name: (SOURCE / name).is_file())
        print("Wiki sources validated")
        return
    if not args.preview:
        verify_clone(SOURCE, "")
    result = render(*committed_sources(args.preview or "main"))
    folder = args.wiki_dir or SOURCE.parent / "syno_photos.wiki"
    if args.preview and not args.wiki_dir and not folder.exists():
        print("Preview validated without wiki clone")
        return
    require(folder.resolve() != SOURCE, "Source and destination must differ")
    changed = compare(folder, result, args.write)
    require(not args.check or not changed, "Wiki differs from export")


def main(argv=None):
    """Parse an explicit operation. No mode stages, commits or pushes."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--validate", action="store_true", help="Check working tree sources"
    )
    mode.add_argument(
        "--preview", metavar="BRANCH", help="Preview a committed local branch"
    )
    mode.add_argument(
        "--check", action="store_true", help="Compare the wiki with local main"
    )
    mode.add_argument(
        "--write", action="store_true", help="Update the wiki from local main"
    )
    parser.add_argument(
        "--wiki-dir",
        type=Path,
        help="Local wiki clone (default: sibling syno_photos.wiki)",
    )
    args = parser.parse_args(argv)
    if args.validate and args.wiki_dir:
        parser.error("--validate does not use a wiki clone")
    try:
        run(args)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
