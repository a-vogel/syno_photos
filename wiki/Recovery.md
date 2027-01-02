# Safety and recovery

- `create`, a new `init`, `rename`, `check` and the preflight for a new `sync` reject identical or nested source, upload and Photos directories within and across albums.
- Inventory stops with exit code 42 if it finds `.syno_photos_quarantine` or names beginning with `.syno_photos_quarantine_`, `.syno_photos_delete_` or `.syno_photos_replace_` inside a media tree. Preserve the entry until you have verified its origin and contents. Journal-based recovery for the two permanent quarantine directories remains available.
- A new `sync` validates all configured albums and plans operations before changing media files.
- Paths are checked against configured boundaries; symbolic links and invalid paths are rejected.
- File copies use reflinks, are staged temporarily, and are verified before being moved into their final locations.
- Files selected for deletion or replacement are quarantined first. Final cleanup happens after commit.
- Manifest updates are transactional, and the previous version is retained as a backup.

## Interrupted rename

Keep scheduled sync paused. If a [rename](Renaming-albums.md) fails during a change, the script attempts to restore the original state. A remaining rename journal blocks new work, including synchronization. Preserve the journal and both folder locations. Use the same installation settings as before.

1. [Preview recovery](Dry-run.md). Check the album ID and original folder path.
2. Run the following command as root and confirm with `y` to restore the original state.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py rename --recover
```

Recovery checks the parent and folder identities and compares the metadata with the known versions. If both folder names exist, neither exists, or an unexpected change is detected, investigate before retrying. Do not overwrite a competing folder or delete the journal.

A successful rollback restores the original folder name, configuration, manifest and prior backup state. Verify the [sync plan](Dry-run.md), [task state](Scheduling.md#optional-scheduler-management) and Photos sharing links. A task left disabled by a previous process requires manual reactivation. Rollback cannot guarantee that a Photo Request will work again.

## When the original folder reappears

After a completed rename, an existing Photo Request can recreate the original folder with different ownership and permissions. Disable the request and check who can access both folders. The recreated folder may contain the only copy of an upload. Back up these files and verify the backup before moving or removing anything.

A second folder alone does not indicate an interrupted transaction. Without a pending rename journal, do not use `rename --recover`. To [reverse a completed rename](Renaming-albums.md#interrupted-rename), first resolve the conflicting path without overwriting either folder.

## Interrupted synchronization or initialization

Finish interrupted transactions before upgrading. If a pending copy, deletion or planned manifest includes a [newly excluded file](Synchronization.md#excluded-files), forward recovery stops with exit code 43. Preserve the journal and backups and finish recovery with the version that started the transaction. Then upgrade and preview synchronization again.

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
