#!/usr/bin/env python3

"""Command-line entry point for Synology Photos synchronization."""

import sys

from _syno_photos.cli import main

if __name__ == "__main__":
    sys.exit(main())
