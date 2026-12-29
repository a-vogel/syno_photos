# Renaming albums

Use `rename` to change the name of an initialized album and its physical Synology Photos folder within the same parent directory. The command cannot move folders between parents or rename virtual albums.

> **Review sharing before you start.** Renaming a folder may invalidate Photo Requests and sharing links, even if you later restore the original name. The script cannot repair links.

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

In a separate test, a direct photo link and membership in a virtual album survived the reverse rename. A Photo Request created before that reversal stopped working. Ordinary folder shares and shared virtual albums were not tested.

## Interrupted rename

If a rename journal remains, keep sync paused and follow [rename recovery](Recovery.md#interrupted-rename). To reverse a successfully completed rename, run `rename` again with the original folder name.

[Wiki home](Home.md)
