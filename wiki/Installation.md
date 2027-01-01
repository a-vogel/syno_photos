# Installation

## Requirements

The DSM 7.4 integration tests and production runs used **DSM 7.4.1-90080 Update 2** on x86_64 with Python 3.8.15 (`/bin/python3`). The minimum supported DSM version has not been established.

Earlier DSM releases may ship a different Python version or lack required system tools. Filesystem operations and ACL inheritance may also behave differently. On an untested system, check `/bin/python3 --version` and run the [isolated DSM tests](Development.md#testing-on-dsm-without-a-git-clone) before using live albums.

- In Synology Photos, open **Settings → Shared Space** and select **Enable Shared Space**. Verify that the `photo` shared folder exists on the [data volume](Configuration.md#supported-synology-photos-spaces).
- Run the script as `root` on Synology DSM.
- Python 3 (the examples use `/bin/python3`). The scripts use the Python standard library and require no packages from PyPI.
- DSM ACL support via `/usr/syno/bin/synoacltool`, Btrfs reflinks (`FICLONE`) and atomic moves via `renameat2` with `RENAME_NOREPLACE`.
- Source, upload, Photos target and runtime directories on the same Btrfs volume. Transaction backups also use reflinks. The script does not fall back to ordinary copying if reflink creation fails.
- Existing project and Photos roots. Each album also needs the folders listed under [Prepare an album manually](Albums.md#prepare-an-album-manually).

## Install the scripts

1. Create a trusted script directory outside user-writable shares. Copy `syno_photos.py`, `setup_syno_photos.py` and the complete `_syno_photos/` package from the same release into it. The examples use `/volume1/custom/scripts/sbin/`.
2. Verify that the data volume, SMB project root and Photos root already exist. Stop scheduled runs and wait for any active process to finish. As root, set `umask 077` in each shell session.
3. Choose one setup method below. [Preview setup](Dry-run.md) before applying changes.

### Interactive setup

For a new installation, run the following command without copying the JSON template first.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/setup_syno_photos.py --interactive
```

1. Press Enter to accept a value in brackets. The data volume defaults to `/volume1`. The suggested administrative base is `custom` on that volume. Change it if you keep settings and logs elsewhere.
2. Enter both existing media roots relative to the data volume, for example `Projects` and `photo`. Setup does not create DSM shares.
3. Review the settings filename and separate album, manifest, runtime and log paths. Keep them outside both media trees. The runtime directory must stay on the data volume. If the base is on a different volume, the runtime default is `custom/run` on the data volume.
4. Leave the optional task name blank to manage scheduling manually. Entering the name of an existing idle root task enables [scheduler management](Scheduling.md#optional-scheduler-management) for later album operations. Setup only checks the task.
5. Choose [file verification](Configuration.md#file-verification). Press Enter twice to accept `adaptive` and a full check interval of 24 hours. Choose `full` to read every file on every sync and skip the interval prompt.
6. Review the JSON and directory plan. Enter at `[y/N]` cancels. Type `y` to recheck the plan, create directories and save the settings. New administrative directories and the settings directory use `root:root` and `0700`. The settings file uses `0600`.
7. Use the printed `create` command for your first album. Keep its `--config` argument, if present, for future manual and scheduled runs.

With `--interactive`, an explicit `--config /absolute/path/to/syno_photos.json` selects the new file and skips the filename prompt. Setup refuses to overwrite an existing file. If setup stops before saving, check for directories already created before retrying.

### Setup with existing settings

For unattended setup or a repeat run, use your existing [installation settings](Configuration.md#installation-settings) or prepare a private copy of the JSON template. Omit `--interactive`.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/setup_syno_photos.py
```

For a custom settings path, pass the same `--config /absolute/path/to/syno_photos.json` to both scripts.

### What setup creates

Setup creates missing directories for album configurations, manifests, runtime data and the log file, plus the two [quarantine directories](#quarantine-directories). It verifies existing directories and leaves their permissions unchanged. You can repeat setup while idle. An existing journal, a nonempty quarantine or an unsafe path requires investigation. Preserve transaction data and resolve the cause before retrying.

Next, [prepare an album](Albums.md). Configure [Task Scheduler](Scheduling.md) only after checking the first synchronization plan.

## Quarantine directories

Setup reserves these permanent directories with the template settings.

- `/volume1/Projects/.syno_photos_quarantine` under `project_root`
- `/volume1/photo/.syno_photos_quarantine` under `photos_root`

Reflinks can cross shared folders on the same supported Btrfs volume. Atomic moves into quarantine and back require the file and its quarantine to be on the same mount and subvolume. A nested subvolume can therefore prevent a move even when cloning works. Transaction backups remain under `run_dir`.

On DSM, creating a directory with mode `0700` alone can leave inherited SMB access in place. Setup explicitly sets permissions through the open directory descriptor and checks for `root:root`, mode `0700` and DSM Linux permissions without inherited ACLs. Keep both directories private and exclude them from album paths. A missing or unsafe quarantine stops the affected operation with exit code 42. Run setup for missing directories when no recovery is pending.

### Visibility in Synology Photos

In the tested setup, administrators consistently saw `.syno_photos_quarantine` as an empty folder in the Shared Space. You can ignore the empty folder. Leave it in place because the script uses it during synchronization and recovery.

Users with **View** access to the parent folder may also see the quarantine folder even if you have not shared it with them directly. Check visibility with a regular user account. In an [isolated test](Development.md#shared-space-checks), both the administrator and the regular user could open the quarantine folder and its subfolder despite mode `0700`. Neither saw the test image, but the test did not establish why.

[Wiki home](Home.md)
