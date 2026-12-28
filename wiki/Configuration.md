# Configuration and paths

Use [setup](Installation.md) to prepare the administrative directories. All `syno_photos.py` commands, including dry runs, require the album configuration, manifest, log and runtime directories to exist. Missing directories or symbolic links at those directory paths cause exit code 31. The examples below use the paths in the supplied template. Adjust them for your installation.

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

The script and its configuration, manifest, log, and runtime files use these paths:

| Purpose | Path | Owner and mode |
|---|---|---|
| Entry script | `/volume1/custom/scripts/sbin/syno_photos.py` | `root:root`, `0644` when invoked with `python3` |
| Modules directory and files | `/volume1/custom/scripts/sbin/_syno_photos/` | Directory `0700`; Python files `0644` |
| Installation settings | `/volume1/custom/etc/syno_photos.json` | `root:root`, `0600` |
| Album configurations | `/volume1/custom/etc/syno_photos_albums/` | Directory `0700`; JSON files `0600` |
| Manifests and backups | `/volume1/custom/etc/syno_photos_manifests/` | Directory `0700`; files `0600` |
| Log file | `/volume1/custom/log/synology-photos.log` | Directory `0700` when created, shared directory allowed (see below). File `0600` recommended |
| Runtime lock, journal, and transaction data | `/volume1/custom/run/` | Directory and transaction directories `0700`; files `0600` |

The first regular run creates `syno_photos.flock` in `run_dir` with mode `0600`. Leave it in place between runs. Its presence does not indicate an active process. All invocations coordinate on the runtime directory while opening the lock file. A dry run before the first regular run holds the directory lock for its entire duration without creating a file. Later dry runs leave the existing lock file unchanged. Use the same runtime directory for every task managing the same albums.

The table shows recommended deployment permissions. Setup enforces `root:root` and `0700` on the album, manifest and runtime directories. The script checks the owner and mode of the runtime directory and lock file, and checks the manifest directory and current manifest file. It does not check the modes of `/volume1/custom`, the script directories and files, existing album JSON files, or the log directory and file. The interactive `create` command requires a root-owned album configuration directory with mode `0700`.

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
| `run_dir` | Relative to `volume_root` | Directory for `syno_photos.flock`, `syno_photos.journal.json` and transaction backups |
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


## Optional scheduler settings

Leave `scheduler_task` at `null` or omit it to manage the schedule yourself. Once the [DSM task](Scheduling.md) exists, set this key to its exact, unique name to enable automatic management during `create`, `init`, `rename` and their recovery steps. Use a nonempty string without leading or trailing whitespace or control characters.

For example, if the task is named `syno_photos`, set `"scheduler_task": "syno_photos"` in the settings file.

Verify that the task runs the correct sync command before granting permission. The program identifies the task by name and DSM metadata without interpreting the script body.

See [scheduler management and limitations](Scheduling.md#optional-scheduler-management) before enabling writes.

[Wiki home](Home.md)
