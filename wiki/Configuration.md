# Configuration and paths

## Supported Synology Photos spaces

Use **Shared Space → Folder View** in Synology Photos to locate the physical folder you want to synchronize. Synology calls the shared folder `/photo`. For example, if DSM stores it at `/volume2/photo`, set `volume_root` to `/volume2` and `photos_root` to `photo`.

| Storage layout | Supported? |
| --- | --- |
| Projects, Shared Space targets and runtime data on the same Btrfs volume | Yes, even when the shares use different subvolumes |
| The same layout with user homes on another volume | Yes, the location of user homes is independent |
| Projects and Shared Space targets on different volumes | No, synchronization requires reflinks on one filesystem |
| Personal Space as a target, even on the project volume | No, only Shared Space folders are supported |

Personal Space uses each user's `/home/Photos` directory. Do not point `photos_root` at a user's home directory or the `homes` share. The script validates filesystem paths and cannot tell which space Synology Photos displays.

See Synology's [Manage Photos](https://kb.synology.com/en-au/DSM/help/SynologyPhotos/managing_photos?version=7) and [User Home Service](https://kb.synology.com/en-br/DSM/tutorial/user_enable_home_service) guides.

## Which paths can use another volume?

The scripts, installation settings, album configurations, manifests and log can all live outside the data volume. Keep them in trusted locations where ordinary users cannot replace files or directories. The project folders, Photos folders and runtime directory must share one Btrfs filesystem.

| Location | How to choose it |
| --- | --- |
| Scripts and modules | Keep both entry scripts and the complete `_syno_photos` package together. The standard layout lets the scripts find the settings automatically. |
| Installation settings | The standard location is `<base>/etc/syno_photos.json` for scripts in `<base>/scripts/sbin`. For another location, supply [`--config FILE`](Command-line-reference.md#syntax) on every invocation, including the scheduled task. |
| Album configurations, manifests and log | Set `album_config_dir`, `manifest_dir` and `log_file` independently using absolute paths. Manifest backups stay alongside their manifests. Only the log directory can use the more permissive shared directory modes described below. |
| Projects, Photos and runtime data | Set `project_root`, `photos_root` and `run_dir` relative to `volume_root`. The lock, journal and temporary transaction data follow `run_dir`. |
| Quarantine directories | Setup creates a permanent `.syno_photos_quarantine` under each of `project_root` and `photos_root`. These locations are fixed. Reflinks can cross Btrfs subvolumes, but an atomic move into quarantine must stay within the same subvolume and mount. |

## How album paths resolve

With the [single-source example](../examples/single-source.json) and the template roots, the paths below are relative to `volume_root`.

| Folder | Resolved path |
| --- | --- |
| Primary project | `Projects/Photography/Summer` |
| Primary source | `Projects/Photography/Summer/Output` |
| Upload destination | `Projects/Photography/Summer/Uploads` |
| Photos target | `photo/Music/Summer of '69` |

Each [secondary project](Albums.md#album-config-examples) also starts at `project_root`. Each source folder is relative to its own project. The upload folder is a direct child of the primary project. Only `photos_target` starts at `photos_root`.

## Layout and permissions

Use [setup](Installation.md) to prepare the administrative directories. All `syno_photos.py` commands, including dry runs, require the album configuration, manifest, log and runtime directories to exist. Missing directories or symbolic links at those directory paths cause exit code 31. The example shows recommended permissions for the supplied template.

```text
/volume1/custom/                         root:root, 0700
├── scripts/                             root:root, 0755
│   └── sbin/                            root:root, 0755
│       ├── setup_syno_photos.py         root:root, 0644
│       ├── syno_photos.py               root:root, 0644*
│       └── _syno_photos/                root:root, 0700
│           └── *.py                     root:root, 0644
├── etc/                                 root:root, 0700
│   ├── syno_photos.json                 root:root, 0600
│   ├── syno_photos_albums/              root:root, 0700
│   └── syno_photos_manifests/           root:root, 0700
├── log/                                 root:root, 0700
└── run/                                 root:root, 0700
```

`*` The entry script can use mode `0755` if you want to execute it directly. Mode `0644` is sufficient when invoking it with `python3`, as in the examples above.

Keep album JSON files, manifests, backups and logs private with mode `0600`. Setup enforces `root:root` and `0700` on the album configuration, manifest and runtime directories. Check the installation directory and script permissions yourself. The rename workflow also checks the existing album configuration and manifest before replacing them.

The first regular run creates `syno_photos.flock` in `run_dir` with mode `0600`. Leave it in place between runs. Its presence does not indicate an active process. All invocations coordinate on the runtime directory while opening the lock file. A dry run before the first regular run holds the directory lock for its entire duration without creating a file. Later dry runs leave the existing lock file unchanged. Use the same runtime directory for every task managing the same albums.

Setup accepts an existing root-owned log directory with full owner access, no group or other write bits and no special mode bits (for example `0700`, `0750` or `0755`). DSM must confirm Linux mode without DSM ACLs. Setup leaves the directory and other logs untouched. If the same directory holds album configurations, manifests or runtime data, the stricter `root:root` and `0700` requirements apply. New directories still use `0700`.

The log file mode is not set by the script. Its mode when first created depends on the process `umask`. Set `umask 077` for both manual and scheduled runs. A new umask leaves existing permissions unchanged. Check the owner and mode of an existing log file separately.

## Installation settings

**All commands except [interactive setup](Installation.md#interactive-setup) require an existing settings file, including previews.** To configure the installation manually, copy the [syno_photos.json](../syno_photos.json) template to `custom/etc/syno_photos.json` on the **installation volume**. For example, an installation under `/volume2/custom/scripts/sbin/` reads `/volume2/custom/etc/syno_photos.json`. The script locates the file relative to the installed `_syno_photos` package. Outside the documented `scripts/sbin/_syno_photos` layout, supply `--config` explicitly.

Edit the copy on the NAS to match your shares. The template uses `Projects` as the SMB share and `photo` as the Photos share. Keep private settings and album files outside the repository.

Keep the settings file outside the album configuration directory. Set its owner to `root:root` and its mode to `0600`. Use a regular file in a trusted directory. The script checks the file owner and mode and rejects symbolic links to the file.

The seven path keys below are required. Paths must not contain `..` components.

| Key | Path type | Purpose |
| --- | --- | --- |
| `volume_root` | Absolute, e.g. `/volume2` | Shared Btrfs data volume. Use `/volume` followed by a positive integer. |
| `project_root` | Relative to `volume_root` | Allowed root for project folders on the SMB share |
| `photos_root` | Relative to `volume_root` | Shared Photos data folder, independent of the package installation path |
| `run_dir` | Relative to `volume_root` | Directory for `syno_photos.flock`, `syno_photos.journal.json`, transaction backups and the verification cache |
| `album_config_dir` | Absolute | Directory containing only album configuration JSON files |
| `manifest_dir` | Absolute | Directory for manifests and their backups |
| `log_file` | Absolute | Full path including the log filename. Adjust external log rotation accordingly. |

For a new installation with data on `/volume2` and administration on `/volume1`, change only `volume_root` in the template. The resulting paths are `/volume2/Projects`, `/volume2/photo` and `/volume2/custom/run`. Provide the two data roots and let setup create the runtime directory. The three absolute administrative paths stay on `/volume1` unless you change them separately.

The script compares Btrfs filesystem IDs for the volume, the three data directories and each configured source, upload and Photos target. If a directory is on a different filesystem or its filesystem cannot be verified, validation fails with exit code 31. This check also runs during dry runs. Actual reflink creation still depends on filesystem support.

To select another location, pass `--config` before the command in every invocation, including scheduled tasks:

```sh
/bin/python3 /volume1/custom/scripts/sbin/syno_photos.py --config /volume2/custom/etc/syno_photos.json check
```

Missing, unreadable or invalid settings stop the command with exit code 22 before the application log opens. Only interactive setup suggests default paths. The main script always reads its settings from the file. Check standard error for details.

Manifests record absolute source paths. Changing `volume_root` does not move files or update manifests. A mismatch stops validation.


## File verification

The [JSON template](../syno_photos.json) and [interactive setup](Installation.md#interactive-setup) use these defaults for new installations. To opt in on an existing installation, add this top-level property to the settings object.

```json
{
  "verification": {
    "mode": "adaptive",
    "full_check_interval_hours": 24
  }
}
```

| Setting | Effect |
| --- | --- |
| `verification.mode` | Required when the object is present. Choose `adaptive` to reuse verified hashes for unchanged albums or `full` to calculate SHA-256 for every inventoried file on every sync. |
| `verification.full_check_interval_hours` | Optional positive integer, default `24`. In adaptive mode the first sync after the interval expires performs a full scan of that album. The interval does not start a scheduled task. |

**Omitting the entire `verification` object keeps full verification.** Running setup with an existing file leaves that file unchanged. See [how sync verifies files](Synchronization.md#file-verification) for limitations and one-time full checks.

Adaptive sync stores disposable records under `run_dir/syno_photos_cache/` as needed. Keep this directory private (`root:root`, `0700`, files `0600`). Reserve it for the script. A missing record causes a full scan. An invalid record or a failed optional save can produce warning 18. Unsafe storage or a failed required invalidation stops the operation with [exit code 46](Exit-codes.md).

## Optional scheduler settings

Leave `scheduler_task` at `null` or omit it to manage the schedule yourself. Once the [DSM task](Scheduling.md) exists, set this key to its exact, unique name to enable automatic management during `create`, `init`, `rename` and their recovery steps. Use a nonempty string without leading or trailing whitespace or control characters.

For example, if the task is named `syno_photos`, set `"scheduler_task": "syno_photos"` in the settings file.

Verify that the task runs the correct sync command before granting permission. The program identifies the task by name and DSM metadata without interpreting the script body.

See [scheduler management and limitations](Scheduling.md#optional-scheduler-management) before enabling writes.

[Wiki home](Home.md)
