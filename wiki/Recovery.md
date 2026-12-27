# Safety and recovery

- `create`, a new `init`, `check` and the preflight for a new `sync` reject identical or nested source, upload and Photos directories within and across albums.
- Inventory stops with exit code 42 if it finds `.syno_photos_quarantine` or names beginning with `.syno_photos_quarantine_`, `.syno_photos_delete_` or `.syno_photos_replace_` inside a media tree. Preserve the entry until you have verified its origin and contents. Journal-based recovery for the two permanent quarantine directories remains available.
- A new `sync` validates all configured albums and plans operations before changing media files.
- Paths are checked against configured boundaries; symbolic links and invalid paths are rejected.
- File copies use reflinks, are staged temporarily, and are verified before being moved into their final locations.
- Files selected for deletion or replacement are quarantined first. Final cleanup happens after commit.
- Manifest updates are transactional, and the previous version is retained as a backup.

## Interrupted transactions

If you started initialization from `create`, use `init --album <id>` for recovery with the saved configuration ID. Keep the same installation settings.

- A journal records transaction progress. An identifiable interrupted transaction is resumed. If the state cannot be resolved safely, rollback is attempted and the script exits with a non-zero status.
- After an interrupted rollback (`rolling_back`), repeat the original `sync` or `init --album ...` command. The run only finishes recovery. Interrupted preparation (`prepared`) checks that original files and manifests are unchanged before discarding incomplete staging data. Both paths report warning 15 on successful recovery. Run the command again to start new work. See [preview limitations](Dry-run.md).
- Manifest rollback copies the backup into the manifest directory, verifies its SHA-256 digest and replaces the file atomically. This allows manifest storage on a separate filesystem. Media files still require Btrfs reflinks.
- Rollback verifies the original file contents, sizes and modification times, the absence of newly created files and the original manifest hashes. Exit code 44 indicates an incomplete rollback. Preserve the journal and backups, investigate the reported error and resolve it before retrying.
- After all manifest updates are committed, recovery only finishes cleanup (`cleaning_up`). Repeat the original command to complete cleanup. A successful recovery reports warning 15. Review the log and run the command again for new work. Rollback is no longer available at this stage.
- Leftover atomic journal-write temporary files are reported with `WARN`. They are not used to resume transactions and are not deleted automatically; review them manually.
- A process lock prevents concurrent script runs.
- New files inherit DSM ACLs from their destination directories. The script does not manage Photos album sharing or add and remove users; configure access to the album separately.

See also [quarantine permissions](Installation.md#quarantine-directories) and [exit codes](Exit-codes.md).

[Wiki home](Home.md)
