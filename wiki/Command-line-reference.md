# Command line reference

Use `setup_syno_photos.py` to prepare an installation. Use `syno_photos.py` to manage albums and synchronize media. Run both as root on DSM. The examples assume the [standard installation layout](Configuration.md).

## How to read a command

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py --config /volume1/custom/etc/syno_photos.json rename --album Summerof69
```

| Part | Meaning |
| --- | --- |
| `/bin/python3 -B` | Python runs the script. Its optional `-B` flag prevents Python from writing bytecode caches. |
| `/volume1/custom/scripts/sbin/syno_photos.py` | Path to the script |
| `--config /volume1/custom/etc/syno_photos.json` | Global option and its value. Omit both when using the automatically detected settings file. |
| `rename` | Subcommand (verb). Write the verb without dashes, just as you would write `create` or `sync`. |
| `--album Summerof69` | Option for this verb and its value. The ID is the configuration filename without `.json`. It stays the same when you rename the folder. |

## Spaces and quotes

The example selects an album by ID. The script then asks for the new folder name. How you enter spaces depends on where you type the value.

| Where you type | Example | Why |
| --- | --- | --- |
| New folder prompt in `rename` | `Summer of '69 - Canada` | Enter the name alone. The apostrophe is part of the name. |
| Project prompt in `create` | `Photography/Summer Trip` | Type spaces directly. Do not escape them with backslashes. |
| Log file prompt in interactive setup | `/volume1/Custom Scripts/log/photos.log` | Enter the full path without surrounding quotes. |
| Shell option for an ID containing spaces | `init --album "My Album"` | The shell passes `My Album` as one argument for `My Album.json`. |
| Shell option for a settings path | `--config "/volume1/Custom Scripts/etc/syno_photos.json"` | Quote the entire path, including the filename. |

At interactive prompts, matching single or double quotes around the whole value trigger a confirmation. Press Enter to retype the value or answer `y` to keep the quotes as literal characters. The usual name and path checks still apply.

In the shell, keep the quoting shown in generated recovery commands. A name containing an apostrophe may require several adjoining quoted segments. In JSON files, always enclose string values in double quotes.

## Syntax

Square brackets mark optional parts. Omit the brackets and replace `FILE`, `ID` and `VERB` with actual values. A flag such as `--interactive` takes no value.

```text
setup_syno_photos.py [--interactive] [--config FILE] [--dry-run]
syno_photos.py [--config FILE] [--dry-run] [VERB [OPTIONS]]
```

- **Setup** has no verb. By default it reads existing settings and prepares directories. With [interactive setup](Installation.md#interactive-setup), `--config FILE` selects where to save the new settings. Setup never overwrites an existing settings file.
- **Main script** defaults to `check` when you omit the verb. Put `--config FILE` before the verb and verb-specific options after it.
- **Previews** accept `--dry-run` before or after the verb. See [Dry run](Dry-run.md) for all preview commands and the `DRY_RUN` environment variable.
- **Help** is available with `-h` or `--help` after either script name. Put it after a verb for that verb's options, for example `syno_photos.py rename --help`.

## Verbs and options

| Verb and options | Action |
| --- | --- |
| [`check`](Synchronization.md) | Validate the configured albums and directories. |
| [`create`](Albums.md) | Define an album interactively and optionally initialize it. |
| [`init --album ID`](Albums.md) | Initialize one album and create its first manifest. The ID is required. |
| [`rename [--album ID]`](Renaming-albums.md) | Rename a Photos folder within its parent. Omit the ID to select an album interactively. |
| [`rename --recover [--album ID]`](Recovery.md#interrupted-rename) | Roll back an interrupted rename. If supplied, the ID must match the journal. |
| [`sync [--full-check]`](Synchronization.md#file-verification) | Synchronize all configured albums. Add `--full-check` to read and hash every inventoried file for this run, overriding adaptive verification. |

At a confirmation prompt, Enter selects the capitalized answer. `[y/N]` defaults to no. After album creation, `Initialize this album now? [Y/n]` defaults to yes. Review the copy plan first.

[Wiki home](Home.md)
