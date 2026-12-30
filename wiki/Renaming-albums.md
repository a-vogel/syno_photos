# Renaming albums

Use `rename` to change the name of an initialized album and its physical Synology Photos folder within the same parent directory. The command cannot move folders between parents or rename virtual albums.

> **Disable Photo Requests for the folder and its subfolders before renaming.** A link may stop working or keep accepting uploads at the old path. Synology Photos can recreate that path. The renamed album will not synchronize those uploads, even when `check` and `sync` report success.

## Before you start

- Check that every configured album has a valid manifest. Finish any [pending recovery](Recovery.md) first.
- Choose a unique album name. The destination must be absent, even if an existing folder is empty.
- Pause scheduled sync manually or configure [scheduler management](Scheduling.md#optional-scheduler-management). Avoid simultaneous folder changes in Photos or over SMB.
- [Preview the rename](Dry-run.md). Use the same settings file for the preview and the actual operation.

## Rename a folder

As root, run the following command and select an album by number.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py rename
```

To skip the selection list, specify the configuration filename without `.json`.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py rename --album Summerof69
```

At **New Photos folder name**, enter `Summer of '69 - Canada` without the parent folder or surrounding quotes. See [Spaces and quotes](Command-line-reference.md#spaces-and-quotes).

| Item | Before | After |
| --- | --- | --- |
| Album name | `Summer of '69` | `Summer of '69 - Canada` |
| Photos target | `Music/Summer of '69` | `Music/Summer of '69 - Canada` |
| Album ID | `Summerof69` | `Summerof69` |
| Configuration and manifest filenames | `Summerof69.json` | `Summerof69.json` |

Review the paths and the scheduler prompt. **Enter cancels** at `[y/N]`. Type `y` to proceed. If the lock is busy, press Enter to retry or Ctrl+C to cancel. The script rechecks the plan under the lock before writing.

The script renames the folder atomically without overwriting an existing destination. It updates the configuration and manifest, retaining the previous manifest as a backup. Source folders, uploads and media stay in place within their respective trees. No media copies or reinitialization are required. Continue using the original ID for future commands.

## Verify the result

1. Run [check and preview the next synchronization](Dry-run.md). The rename alone should cause no copies or deletions.
2. Verify the task state in DSM. If the task was already disabled, it stays disabled.
3. Refresh the Shared Space in Synology Photos. Check the new name, open a photo as an intended user and review folder permissions and active shares.

On DSM 7.4.1 with Synology Photos 1.9.1, the Manager role survived a rename and its reversal. A page refresh showed the restored name for both users. For nested folders, see [parent permissions](Albums.md#folder-permissions).

Recreate affected Photo Requests with the new destination. Upload a test image and verify its actual location before distributing the new link. If the [original folder reappears](Recovery.md#when-the-original-folder-reappears), check it for uploads before attempting a reverse rename.

## Sharing behavior observed in tests

On DSM 7.4.1 Update 2 with Synology Photos 1.9.1-10928, a folder share, a shared virtual album and a direct photo link remained usable after a rename. A Photo Request for a subfolder also accepted an upload, but Synology Photos recreated the original path and saved the file there. A subsequent sync completed successfully without copying that file to the project's upload folder.

In a separate test, a direct photo link and virtual album membership survived a reverse rename, but a Photo Request stopped working. Always verify your own links after a rename or rollback.

## Interrupted rename

If a rename journal remains, keep sync paused and follow [rename recovery](Recovery.md#interrupted-rename). To reverse a successfully completed rename, run `rename` again with the original folder name.

[Wiki home](Home.md)
