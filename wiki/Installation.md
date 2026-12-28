# Installation

## Requirements

The DSM 7.4 integration tests and production runs used **DSM 7.4.1-90080 Update 2** on x86_64 with Python 3.8.15 (`/bin/python3`). The minimum supported DSM version has not been established.

Earlier DSM releases may ship a different Python version or lack required system tools. Filesystem operations and ACL inheritance may also behave differently. On an untested system, check `/bin/python3 --version` and run the [isolated DSM tests](Development.md#testing-on-dsm-without-a-git-clone) before using live albums.

- Run the script as `root` on Synology DSM.
- Python 3 (the examples use `/bin/python3`). The scripts use the Python standard library and require no packages from PyPI.
- DSM ACL support via `/usr/syno/bin/synoacltool`, Btrfs reflinks (`FICLONE`) and atomic moves via `renameat2` with `RENAME_NOREPLACE`.
- Source, upload, Photos target and runtime directories on the same Btrfs volume. Transaction backups also use reflinks. The script does not fall back to ordinary copying if reflink creation fails.
- Existing project and Photos roots. Each album also needs the folders listed under [Prepare an album manually](Albums.md#prepare-an-album-manually).

## Install the scripts

1. Create the trusted script and settings directories shown in [Configuration and paths](Configuration.md). Keep them outside user-writable shares. Copy `syno_photos.py`, `setup_syno_photos.py` and the complete `_syno_photos/` package from the same release into `custom/scripts/sbin/`.
2. Install and edit the required [installation settings](Configuration.md#installation-settings). Verify that `volume_root`, `project_root` and `photos_root` already exist and point to the intended data locations.
3. Stop scheduled runs and wait for any active process to finish. As root, set `umask 077` in the shell before the first manual run. Repeat this in each new session so newly created logs are private. Then [preview setup](Dry-run.md) and review every path. Then run the command below with preview mode disabled.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/setup_syno_photos.py
```

For a custom settings path, pass the same `--config /absolute/path/to/syno_photos.json` to both scripts.

Setup creates missing directories for album configurations, manifests, runtime data and the log file, plus the two [quarantine directories](#quarantine-directories). It verifies existing directories and leaves their permissions unchanged. You can repeat setup while idle. An existing journal, a nonempty quarantine or an unsafe path requires investigation. Preserve transaction data and resolve the cause before retrying.

Next, [prepare an album](Albums.md). Configure [Task Scheduler](Scheduling.md) only after checking the first synchronization plan.

## Quarantine directories

Setup reserves these permanent directories with the template settings.

- `/volume1/Projects/.syno_photos_quarantine` under `project_root`
- `/volume1/photo/.syno_photos_quarantine` under `photos_root`

Reflinks can cross shared folders on the same supported Btrfs volume. Atomic moves into quarantine and back require the file and its quarantine to be on the same mount and subvolume. A nested subvolume can therefore prevent a move even when cloning works. Transaction backups remain under `run_dir`.

On DSM, creating a directory with mode `0700` alone can leave inherited SMB access in place. Setup explicitly sets permissions through the open directory descriptor and checks for `root:root`, mode `0700` and DSM Linux permissions without inherited ACLs. Keep both directories private and exclude them from album paths. A missing or unsafe quarantine stops the affected operation with exit code 42. Run setup for missing directories when no recovery is pending.

**Shared Space visibility.** Synology Photos may show `.syno_photos_quarantine` and its subfolders even with mode `0700` and DSM Linux permissions. In an isolated test, both an administrator and a user with View access to the parent could open the folders. Neither saw the test image. This observation does not guarantee that quarantined media are inaccessible. See [test limitations](Development.md#shared-space-checks). Leave the installed directories in place and check visibility with your own user roles.

[Wiki home](Home.md)
