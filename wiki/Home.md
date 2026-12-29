# syno_photos guide

This guide covers physical folders in the Synology Photos [Shared Space](Configuration.md#supported-synology-photos-spaces) only.

1. [Check requirements and copy the scripts](Installation.md).
2. Review [paths and permissions](Configuration.md). Choose [interactive setup](Installation.md#interactive-setup) or prepare the settings file manually.
3. [Preview changes](Dry-run.md), then [run setup](Installation.md#install-the-scripts).
4. [Create and initialize an album](Albums.md) using *Summer of '69* or the multiple-source example.
5. [Review the synchronization rules](Synchronization.md) and verify a manual run.
6. [Schedule regular runs](Scheduling.md) and configure notifications.

## Reference

- [Command line reference](Command-line-reference.md) — syntax, verbs, options and quoting.
- [Which paths can use another volume?](Configuration.md#which-paths-can-use-another-volume)

## Operations

- [Rename an album](Renaming-albums.md) and review permissions and sharing links.
- [Scheduling and logging](Scheduling.md) — configure DSM notifications and log rotation.
- [Exit codes](Exit-codes.md) — interpret warnings and failures.
- [Safety and recovery](Recovery.md) — handle interrupted transactions, rollback and cleanup.

## Contributors

[Development and testing](Development.md) covers pre-commit, GitHub Actions, [CodeQL scanning](Development.md#code-scanning-with-codeql) and isolated DSM tests.
