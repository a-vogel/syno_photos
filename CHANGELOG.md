# Changelog

For changes merged into `dev` since the latest release, see the [development changelog](https://github.com/a-vogel/syno_photos/blob/dev/CHANGELOG.md).

## 1.2.0 – 2027-01-02

### Added

- Set `verification.mode` to `adaptive` to reuse verified hashes for unchanged albums. A metadata change triggers a full album scan. Changes invisible to metadata checks may go undetected until the next full scan. Existing configurations without this setting keep full SHA-256 verification. ([#21](https://github.com/a-vogel/syno_photos/pull/21))
- Use `sync --full-check` to force a full scan, including during a dry run. In adaptive mode, the first sync after the verification interval expires performs a full check of the album. The default interval is 24 hours. Set `verification.full_check_interval_hours` to a positive integer to change the interval. Previews never refresh the cache. ([#21](https://github.com/a-vogel/syno_photos/pull/21))

### Changed

- [Interactive setup](wiki/Installation.md#interactive-setup) and the [settings template](syno_photos.json) now default to adaptive verification with a 24-hour full check interval. Choose `full` during setup to hash every file on every sync. Existing settings files are left untouched. ([#22](https://github.com/a-vogel/syno_photos/pull/22))
- [Unchanged sync runs](wiki/Synchronization.md#runs-without-changes) skip journal and backup creation when no media or manifest updates are needed. ([#19](https://github.com/a-vogel/syno_photos/pull/19))
- Initialization and sync now skip [AppleDouble files, Windows metadata and temporary files](wiki/Synchronization.md#excluded-files) matching `._*`, `Thumbs.db`, `desktop.ini`, `*.part` or `*.tmp`. The next successful sync removes their manifest entries and leaves the files in place. Finish interrupted transactions before upgrading. ([#18](https://github.com/a-vogel/syno_photos/pull/18))
- [Album renaming](wiki/Renaming-albums.md) and rollback now explain why you should disable affected Photo Requests first. Existing links can recreate the old folder and save uploads outside the synchronized album. ([#15](https://github.com/a-vogel/syno_photos/pull/15))

### Fixed

- Sync warnings for deletions and resolved conflicts now include the album name alongside the relative file path so you can identify the affected album in DSM task emails. ([#23](https://github.com/a-vogel/syno_photos/pull/23))
- Routine source updates and Photos-only edits to uploads no longer trigger conflict warning 17. Synchronization directions and conflict resolution stay the same. ([#17](https://github.com/a-vogel/syno_photos/pull/17))
- Sync summaries now count matching new files and identical edits on both sides as unchanged. ([#17](https://github.com/a-vogel/syno_photos/pull/17))
- Empty primary and secondary folders no longer block synchronization of all albums when the manifest tracks no files from those folders. Missing folders and empty sources with tracked files still stop the run. ([#16](https://github.com/a-vogel/syno_photos/pull/16))

### Development

- Add protected per-album verification cache storage and validate optional verification settings. ([#20](https://github.com/a-vogel/syno_photos/pull/20))
- Add a [local wiki exporter](wiki/Development.md#publishing-the-wiki) and validate wiki pages and internal links in CI. ([#14](https://github.com/a-vogel/syno_photos/pull/14))

## 1.1.1 – 2026-12-29

### Changed

- Clarify the [Shared Space requirements](wiki/Configuration.md#supported-synology-photos-spaces), folder permission inheritance and how mobile backups enter synchronization. Personal Spaces remain unsupported. ([#11](https://github.com/a-vogel/syno_photos/pull/11))
- Interactive setup, `create` and `rename` now ask before keeping [surrounding quotes](wiki/Command-line-reference.md#spaces-and-quotes) in names or paths. Press Enter to retype the value. ([#10](https://github.com/a-vogel/syno_photos/pull/10))

### Fixed

- Quote album IDs in the recovery hint for interrupted initialization so spaces and apostrophes survive shell parsing. ([#10](https://github.com/a-vogel/syno_photos/pull/10))
- Reopen the active log after [external rotation](wiki/Scheduling.md#external-log-rotation) replaces it, so subsequent messages reach the new file. ([#9](https://github.com/a-vogel/syno_photos/pull/9))
- Clarify lock contention messages when an external maintenance task holds the process lock. ([#9](https://github.com/a-vogel/syno_photos/pull/9))

## 1.1.0 – 2026-12-28

### Added

- Run [interactive setup](wiki/Installation.md#interactive-setup) with `setup_syno_photos.py --interactive` to preview paths, create protected directories and save a new settings file. Existing settings are never overwritten. ([#5](https://github.com/a-vogel/syno_photos/pull/5))
- [Rename an album](wiki/Renaming-albums.md) within its parent folder with `rename`. The album ID and source paths stay the same. Use `rename --recover` to roll back an interrupted rename. Review sharing links and Photo Requests after renaming. ([#3](https://github.com/a-vogel/syno_photos/pull/3))
- Set [`scheduler_task`](wiki/Scheduling.md#optional-scheduler-management) to let the script temporarily pause a DSM task during album creation, initialization, renaming and recovery. Scheduler management is off by default. Exit code 25 indicates a scheduler problem. ([#2](https://github.com/a-vogel/syno_photos/pull/2), [#3](https://github.com/a-vogel/syno_photos/pull/3))

### Changed

- After creating an album, `create` now previews the [initial copy plan](wiki/Albums.md). Press Enter to initialize the album or type `n` to defer initialization. If the plan changes, the script asks for confirmation again. ([#2](https://github.com/a-vogel/syno_photos/pull/2))

### Documentation

- Clarify [which files can live on another volume](wiki/Configuration.md#which-paths-can-use-another-volume) and how album paths resolve. ([#6](https://github.com/a-vogel/syno_photos/pull/6))
- Add a [command-line reference](wiki/Command-line-reference.md) covering both scripts, option placement and confirmation defaults. ([#6](https://github.com/a-vogel/syno_photos/pull/6))

### Development

- Guard `main` and `dev` against direct local commits with pre-commit. GitHub Actions now runs pre-commit alongside unit tests on pushes and pull requests. ([#1](https://github.com/a-vogel/syno_photos/pull/1))
- Automate pre-commit hook updates through pull requests and keep the Black version used by `blacken-docs` in sync with the Black hook. ([#1](https://github.com/a-vogel/syno_photos/pull/1))
- Extend unit and DSM integration tests to cover interactive initialization, rename collisions and recovery after process interruption. Unit tests also simulate scheduler failures. ([#2](https://github.com/a-vogel/syno_photos/pull/2), [#3](https://github.com/a-vogel/syno_photos/pull/3))

### Validation

All 173 unit tests passed on DSM 7.4.1-90080 Update 2 with Python 3.8.15 and Btrfs. Native DSM integration tests passed using isolated test data.

Dry runs of the installed version and the 1.1.0 release candidate produced identical synchronization plans using the same production configurations and manifests. No configuration or manifest migration is required.

## 1.0.0 – 2026-12-25

Initial public release of syno_photos for Synology DSM.

### Features

- Synchronize multiple SMB sources with physical Synology Photos folders using Btrfs reflinks. Collect new Photos uploads in the primary project.
- Prepare directories with the setup script and configure albums interactively or with [JSON examples](wiki/Albums.md#album-config-examples).
- Check for overlapping directories and [preview changes](wiki/Dry-run.md) before writing media.
- Track file ownership in manifests and recover interrupted transactions using a journal, protected quarantine directories and rollback.
- Schedule runs in DSM and diagnose warnings and errors with [exit codes](wiki/Exit-codes.md) and application logs.

### Validation

All 109 unit tests and 23 native integration tests passed on DSM 7.4.1-90080 Update 2 with Python 3.8.15 and Btrfs.
