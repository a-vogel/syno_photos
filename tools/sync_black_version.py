"""Synchronize the Black pin in the project's pre-commit configuration."""

import argparse
import re
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1] / ".pre-commit-config.yaml"
VERSION = r"[0-9]+(?:\.[0-9]+)+(?:a[0-9]+|b[0-9]+|rc[0-9]+)?"


def _one(pattern, text, label):
    matches = list(re.finditer(pattern, text, re.MULTILINE))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one {label}. Check {CONFIG.name}.")
    return matches[0]


def _repo(text, name):
    """Match only the project's block layout to preserve comments and formatting."""
    url = re.escape("https://github.com/" + name)
    return _one(rf"^  - repo: {url}\n(?:^    .*\n?)+", text, name)


def synchronize(text):
    """Replace only the dependency version, failing closed on layout changes."""
    mirror = _repo(text, "psf/black-pre-commit-mirror")
    docs = _repo(text, "asottile/blacken-docs")
    rev = _one(rf"^    rev: v?({VERSION})$", mirror[0], "Black revision")
    _one(r"^      - id: black$", mirror[0], "Black hook")
    pin = _one(
        rf"^      - id: blacken-docs\n        additional_dependencies: "
        rf"\[black==({VERSION})\]$",
        docs[0],
        "blacken-docs hook with a pinned Black dependency",
    )
    start, end = pin.span(1)
    return text[: docs.start() + start] + rev[1] + text[docs.start() + end :]


def main():
    """Check without writing or update the pin in place."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail on a stale pin")
    args = parser.parse_args()
    original = CONFIG.read_text(encoding="utf-8")
    try:
        updated = synchronize(original)
    except ValueError as exc:
        parser.error(str(exc))
    if updated != original:
        if args.check:
            parser.exit(
                1, "Black versions differ. Run python3 tools/sync_black_version.py\n"
            )
        CONFIG.write_text(updated, encoding="utf-8")


if __name__ == "__main__":
    main()
