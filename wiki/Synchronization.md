# Synchronization

After [initialization](Albums.md#initialize-an-album), run `check` (the default command) to validate all configurations and manifests.

```sh
/bin/python3 /volume1/custom/scripts/sbin/syno_photos.py check
```

[Preview synchronization](Dry-run.md) and review the plan for every album. A regular run can replace or delete files. To apply the plan, run:

```sh
/bin/python3 /volume1/custom/scripts/sbin/syno_photos.py sync
```

Review the [log](Scheduling.md#logs-and-log-rotation) and [exit code](Exit-codes.md) before enabling the [scheduled task](Scheduling.md).

## File verification

Every sync scans the configured folders. The [verification mode](Configuration.md#file-verification) determines when the script reads file contents.

- **Full** calculates SHA-256 for every inventoried file on every sync.
- **Adaptive** starts with a full scan. For each album, it checks the configuration, manifest and relative paths, then compares device, inode, size, modification time and status change time on both the source and Photos sides. Only a complete match with a valid, unexpired record allows reuse of the manifest hashes.
- A mismatch, a missing record or an expired interval triggers a full scan of the affected album. Other albums can still use their records. Files whose status changed within two seconds of the scan are too recent for reuse. After media or manifest changes, expect another full scan before reuse resumes.

**A content change that leaves all checked metadata unchanged can escape detection until the next full scan.** Choose full mode if every sync must detect such changes. Initialization, recovery and file operations retain their content checks.

For a one-time full scan of all albums, run the following command. This is a regular sync and can change or delete media. Use the [full preview](Dry-run.md) to inspect the plan first.

```sh
/bin/python3 /volume1/custom/scripts/sbin/syno_photos.py sync --full-check
```

The log reports how many albums used cached hashes and how many received a full scan. Only a successful regular sync can refresh a record after a stable full scan. Cache hits and previews leave the previous full check time unchanged.

## Runs without changes

If no media operations are planned and every planned manifest matches the validated manifest on disk, the log reports `Skipping transaction` and `0 manifests committed`. The run creates no new journal or transaction backups. Existing warnings still affect the exit code.

Zero copies and deletions alone do not guarantee this outcome. For example, a new identical file on both sides still needs a manifest entry. If any album needs an update, sync uses the regular transaction for all albums. Recovery of interrupted transactions takes precedence.

## Mobile backups and other uploads

Check the destination folder before enabling mobile photo backup. A backup to Personal Space or a Shared Space folder outside all configured targets stays outside the synchronization plan.

Files added anywhere inside a configured Photos target follow the same rules whether they arrive through mobile backup, a Photo Request or a manual upload. For example, a new file with no matching source or upload is copied to the primary project's upload folder. Users with access to that SMB folder may then see the file.

## Synchronization rules

The script uses a manifest to track files and their ownership across primary and optional secondary sources, the Photos target, and the upload folder.

For files already tracked by the manifest, the table assumes the same owner and relative path. An upload is a file tracked in the primary project's upload folder.

| Change since the last run | Result |
| --- | --- |
| New or modified file in a primary or secondary source | Copy the source version to Photos |
| Source file edited or removed only in Photos | Restore the source version in Photos |
| File removed from its source | Delete the remaining Photos copy |
| New file in Photos with no matching source or upload | Copy it to Uploads |
| New file in Uploads with no matching Photos file | Copy it to Photos |
| Upload edited only in Photos | Update the copy in Uploads |
| Upload edited only in Uploads | Update the copy in Photos |
| Upload edited differently on both sides | Replace the upload copy with the Photos version |
| Upload deleted only in Photos | Restore it from Uploads |
| Upload deleted from Uploads | Delete the remaining Photos copy |

**Deleting an upload from the project can remove the Photos copy even if it has been edited.** Review planned deletions before running synchronization. A deletion warning does not stop a regular run.

- **Plan totals:** `unchanged` counts matching files that need no copy, including new pairs and identical edits on both sides. The manifest can still change. A tracked file removed from both sides drops out of the manifest without a file operation.
- **Conflict warnings:** Exit code 17 applies when a source overwrites a different Photos edit or Photos replaces a conflicting edit in Uploads. Routine updates in either direction do not trigger this warning.
- **Conflicts:** File contents are compared by hash; timestamps do not determine the winner. Different contents at a relative path not yet recorded in the manifest cause the run to abort.
- **Manual configuration changes:** Changes to sources or album mappings must remain consistent with the existing manifest. The script checks this consistency and aborts on unresolved changes.

## Excluded files

Initialization and synchronization skip the following regular files in every source, upload folder and Photos target, including subfolders. The rules apply to the filename only. A directory named `work.tmp`, for example, is still scanned.

| Filename or pattern | Matching |
| --- | --- |
| `.DS_Store` | Exact name |
| `._*` | Any name starting with `._` (AppleDouble) |
| `Thumbs.db`, `desktop.ini` | Case-insensitive names |
| `*.part`, `*.tmp` | Case-insensitive suffixes |

The script still skips DSM metadata under `@eaDir`. It rejects symbolic links and reserved transaction names before applying file exclusions. Incomplete internal copies matching `.syno_photos_copy_*.tmp` still trigger warning 12. Other files, including XMP, AAE and MOV files, remain eligible for synchronization.

The first successful regular sync drops previously tracked excluded files from the active manifest. It leaves existing copies in place, even if a copy is missing on the other side. A preview does not update the manifest. Review any existing files separately before manual cleanup.

## Notes and limitations

- The Photos target, project folder, primary source folder, and upload folder must exist before initialization and synchronization. Configured secondary source folders must also exist.
- A primary or secondary source may be empty if the manifest tracks no files from that source. This lets you initialize an album before adding photos. Excluded files do not count toward this check. If a source with tracked media becomes empty, synchronization stops for all albums before any changes. This safeguard does not apply to the upload folder.
- Only `create` prepares missing upload and Photos target folders. Source folders must already exist.
- The script synchronizes files, not empty directories. Synology metadata such as `@eaDir` is ignored during file discovery.
- Filenames containing line breaks are not supported.
- Technical failures or unresolved conflicts result in a non-zero exit status.

[Wiki home](Home.md)
