# Preview changes with a dry run

Use `--dry-run` to inspect one step at a time. Review the paths, conflicts, copies and deletions before running that step without the flag. Each preview assumes the preceding steps have been completed for real.

| Stage | What to check |
| --- | --- |
| [Setup](Installation.md) | Administrative paths and both quarantine directories |
| [Create](Albums.md) | Proposed folders and JSON only. The media preview runs after you confirm creation in a real run |
| Initialize | Initial copy plan for a new album without a manifest |
| [Check](Synchronization.md) | Configuration and manifest consistency for initialized albums |
| Sync | Changes across all initialized albums |

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/setup_syno_photos.py --dry-run
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py create --dry-run
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py init --album Summerof69 --dry-run
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py check --dry-run
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py sync --dry-run
```

For `syno_photos.py`, the flag can go before or after the subcommand. Both scripts also accept the environment variable `DRY_RUN` (default `0`). Values such as `1`, `true`, `yes` and `on` enable previews. Unset the variable before applying changes.

Previews still require root privileges and the [settings file](Configuration.md). The main script also requires the administrative directories and coordinates with other runs through the process lock. It writes diagnostics to the console and leaves media, configurations, manifests and the application log unchanged. A pending transaction can prevent a preview with [exit code 43](Exit-codes.md). See [recovery](Recovery.md) before retrying.

[Wiki home](Home.md)
