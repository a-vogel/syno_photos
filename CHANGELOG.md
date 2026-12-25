# Changelog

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
