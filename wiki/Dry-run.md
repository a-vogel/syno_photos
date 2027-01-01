# Preview changes with a dry run

Use `--dry-run` to inspect one step at a time. Review the paths, conflicts, copies and deletions before running that step without the flag. Each preview assumes the preceding steps have been completed for real.

| Stage | What to check |
| --- | --- |
| [Interactive setup](Installation.md#interactive-setup) | Proposed settings and directories for a new installation. No file is written and no final confirmation is required |
| [Setup with existing settings](Installation.md) | Administrative paths and both quarantine directories |
| [Create](Albums.md) | Proposed folders and JSON only. The media preview runs after you confirm creation in a real run |
| Initialize | Initial copy plan for a new album without a manifest |
| [Check](Synchronization.md) | Configuration and manifest consistency for initialized albums |
| Sync | Changes across all initialized albums |
| [Rename](Renaming-albums.md) | Select the album, enter a new folder name and review both paths |
| [Rename recovery](Recovery.md#interrupted-rename) | With a pending rename journal, verify the original folder to restore |

For a first installation without a settings file, use this preview. Run interactive setup again to apply your choices.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/setup_syno_photos.py --interactive --dry-run
```

With a settings file in place, preview the relevant step below.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/setup_syno_photos.py --dry-run
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py create --dry-run
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py init --album Summerof69 --dry-run
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py check --dry-run
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py sync --dry-run
```

The sync preview follows your [verification mode](Configuration.md#file-verification). To read and hash every inventoried file regardless of cache state, use this alternative. Neither preview writes the cache or advances the full check interval.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py sync --full-check --dry-run
```

For an existing album, preview a rename with the first command. Use the second command only if a rename was interrupted. Neither preview pauses a scheduled task or asks for confirmation.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py rename --album Summerof69 --dry-run
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py rename --recover --dry-run
```

For `syno_photos.py`, the flag can go before or after the subcommand. Both scripts also accept the environment variable `DRY_RUN` (default `0`). Values such as `1`, `true`, `yes` and `on` enable previews. Unset the variable before applying changes.

All previews require root privileges. Only interactive setup can run without an existing [settings file](Configuration.md). The main script also requires the administrative directories and coordinates with other runs through the process lock. It writes diagnostics to the console and leaves media, configurations, manifests and the application log unchanged. A pending rename journal blocks sync with [exit code 40](Exit-codes.md). Other pending transactions can prevent a preview with code 43. See [recovery](Recovery.md) before retrying.

[Wiki home](Home.md)
