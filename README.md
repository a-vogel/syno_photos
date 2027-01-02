# syno_photos

**[GitHub Wiki](https://github.com/a-vogel/syno_photos/wiki)** · [Documentation for this version](wiki/Home.md)

Synchronize files between SMB project folders and physical folders in the **Shared Space** of Synology Photos on DSM. Each album combines one primary source with optional secondary sources. New files added to a configured Photos folder flow back to the primary project's upload folder.

**Scope:** Personal Spaces and virtual albums are unsupported. See [supported storage layouts](wiki/Configuration.md#supported-synology-photos-spaces).

Source files take precedence over edits in Photos. **Deleting a file from a source or the upload folder can delete its Photos copy.** Review the [synchronization rules](wiki/Synchronization.md) and keep independent backups. The script stages changes and records transaction progress for [recovery](wiki/Recovery.md).

New installations use [adaptive file verification](wiki/Synchronization.md#file-verification) by default. Sync can reuse verified SHA-256 hashes for unchanged albums. By default, the first sync after 24 hours checks the album in full again. Existing configurations without a `verification` section continue to hash every file on every sync.

## Requirements

**Tested on Synology DSM 7.4** (7.4.1-90080 Update 2, x86_64) with Python 3.8.15. Compatibility with earlier DSM releases is unverified. See [installation requirements](wiki/Installation.md#requirements) for details.

- Synology DSM with Python 3, root access and `/usr/syno/bin/synoacltool`.
- Synology Photos with Shared Space enabled and an existing `photo` shared folder.
- One Btrfs volume for source, upload, Photos and runtime directories. Copies use reflinks (`FICLONE`) and initially share data blocks. There is no ordinary copy fallback.
- Existing project and Photos roots, plus the source folders you want to synchronize.

## Getting started

1. [Install the scripts](wiki/Installation.md). For a new installation, use [interactive setup](wiki/Installation.md#interactive-setup) to generate the settings or edit a copy of [syno_photos.json](syno_photos.json).
2. [Preview changes](wiki/Dry-run.md) before running setup, initializing albums or synchronizing.
3. [Create and initialize an album](wiki/Albums.md) in one interactive session, or adapt the [single-source](examples/single-source.json) or [multiple-source](examples/multiple-sources.json) example. Review the copy plan and Photos permissions before pressing Enter to initialize. Type `n` to defer. For existing installations, pause scheduled sync manually or enable [optional scheduler management](wiki/Scheduling.md#optional-scheduler-management).
4. [Check and synchronize](wiki/Synchronization.md) manually before enabling [DSM Task Scheduler](wiki/Scheduling.md).

## Album maintenance

- [`rename`](wiki/Renaming-albums.md) changes a Photos folder name within its parent while keeping the album ID, sources and media intact. Disable affected Photo Requests first. They can recreate the old folder and save uploads outside the synchronized album.
- [`rename --recover`](wiki/Recovery.md#interrupted-rename) rolls back an interrupted rename using the transaction journal.

## Documentation and development

The [wiki](wiki/Home.md) covers [path and volume requirements](wiki/Configuration.md), [command-line syntax](wiki/Command-line-reference.md), [exit codes](wiki/Exit-codes.md) and troubleshooting.

- [Changelog](CHANGELOG.md) covers published releases.
- [Upcoming changes](https://github.com/a-vogel/syno_photos/blob/dev/CHANGELOG.md) lists changes merged into `dev` for the next release.

GitHub Actions runs unit tests and pre-commit checks in parallel on pushes and pull requests. Both `main` and `dev` require [CodeQL scanning](wiki/Development.md#code-scanning-with-codeql) before merging. The [development guide](wiki/Development.md) covers local tests, pre-commit hooks and DSM integration tests.

[MIT license](LICENSE)
