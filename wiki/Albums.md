# Album setup and initialization

In `syno_photos`, an **album** is a configuration that maps one or more sources to a physical folder in the [Shared Space](Configuration.md#supported-synology-photos-spaces). Choose the folder in Folder View. Virtual albums in the Albums tab are outside the scope of synchronization.

## Prepare an album interactively

Run the following command as root in a terminal. Pause scheduled synchronization manually or use [optional scheduler management](Scheduling.md#optional-scheduler-management) until initialization is complete because `check` and `sync` require a manifest for every configuration.

```sh
/bin/python3 -B /volume1/custom/scripts/sbin/syno_photos.py create
```

1. Enter a Photos folder relative to `photos_root`. Its parent must exist. The last folder name becomes the album name exactly as entered. For example, `Music/Summer of '69` gives the album name `Summer of '69`.
2. Press Enter to accept the suggested configuration ID (`Summerof69` in this example) or enter another ID without `.json`. Suggestions preserve case, letters, digits, hyphens and underscores. They expand German umlauts and ß and omit spaces and other punctuation. Enter an ID manually if the suggestion is empty or already taken.
3. Enter the primary project relative to `project_root` and an existing source folder relative to that project. Both inputs are required. Accept `Uploads` or name another direct child of the primary project.
4. Enter each optional secondary project and its existing source folder. Press Enter at the secondary project prompt to finish.
5. Review the paths and JSON. If the configured task is enabled, `yes` authorizes both the temporary pause and album creation. Press Enter at `[y/N]` to cancel without changes. The [dry-run option](Dry-run.md) stops after this preview.
6. After saving the configuration, `create` automatically previews initialization. Review the paths, planned copies in **both directions**, identical files and proposed manifest size. Files found only in Photos go to the primary project's upload folder. This preview leaves media and manifests untouched.
7. Verify the physical folder and sharing permissions in Synology Photos. The command does not create a virtual album or grant access. At `Initialize this album now? [Y/n]`, **press Enter to copy media and create the first manifest**, or type `n` to defer. Even an empty album needs its first manifest.
8. After successful initialization, [check the installation](Synchronization.md) and verify the scheduler state in DSM.

Invalid entries prompt again for the same field. The program rechecks the complete plan under the process lock before writing.

If another process holds the lock, press Enter to retry or Ctrl+C to cancel. The program releases the lock during confirmation and checks the plan again before writing. If the album configuration, inventories or copy plan change, review the new preview and confirm again. A conflict stops initialization. The same lock retry is available for `rename`. Standalone `init`, `check` and `sync` report exit code 24 on contention.

`create` reuses existing directories and applies DSM ACL inheritance to newly created folders. It publishes the configuration with mode `0600` without overwriting existing files. If `create` fails midway, inspect any newly created folders before retrying. They are left in place to protect user data.

**If you defer, cancel at the second prompt or encounter a preview error**, the configuration and folders remain in place. Keep scheduled sync paused. Resolve any conflicts, then [initialize the saved album](#initialize-an-album) with `init`. Running `create` again with the same ID will fail. If execution was interrupted after confirmation, follow [recovery instructions](Recovery.md).

For the [single-source example](../examples/single-source.json), use these answers with the template settings.

| Prompt | Answer | Required beforehand |
| --- | --- | --- |
| Photos folder | `Music/Summer of '69` | `/volume1/photo/Music` |
| Album ID | Accept `Summerof69` | The ID must be available |
| Primary project | `Photography/Summer` | `/volume1/Projects/Photography/Summer` |
| Primary source folder | `Output` | The project's `Output` directory |
| Upload folder | Accept `Uploads` | The primary project |
| Secondary project | Press Enter to finish | No additional source |

## Folder permissions

Synology Photos lets you [set Shared Space permissions](https://kb.synology.com/en-global/DSM/tutorial/How_do_I_set_access_permissions_for_Synology_Photos_Shared_Space) on the first two folder levels under `/photo`. Deeper folders inherit the second level's permissions. For example, `Music/Summer of '69/Canada` inherits access from `Music/Summer of '69`. Choose a first- or second-level folder if the album needs its own permissions.

For a nested album, DSM may require **View** on the parent before you can grant **Manager** on the child. In the example above, check access to `Music` before assigning the role on `Summer of '69`. Review which other folders the parent permission exposes.

To change an initialized album's folder name, use [rename](Renaming-albums.md). Editing the target path alone leaves the folder and metadata out of sync.

## Prepare an album manually

Before initialization:

1. Complete the [installation settings](Configuration.md#installation-settings) and create the project folder on the SMB share.
2. Create the primary `source_folder` and any desired secondary source folders. Secondary sources are optional.
3. Create the `upload_folder` inside the primary project folder.
4. Create the physical target folder under `photos_root`. Configure access in Synology Photos and check DSM permissions. Assign each target to exactly one configuration, even across different projects.
5. Save the album configuration as a JSON file in the configured album directory (see [Album config examples](#album-config-examples)).
6. Review the initialization plan in [preview mode](Dry-run.md), then initialize the album.

## Album config examples

Each JSON filename in `album_config_dir` without its `.json` suffix is the configuration ID. Relative `project` paths start at `project_root` for both primary and secondary sources. Relative `photos_target` paths start at `photos_root`. Absolute paths are rejected even inside the configured roots. The `source_folder` and `upload_folder` paths remain relative to each project.

Copy one of these files into `album_config_dir` and adapt the copy to your folders. Keep the originals in the repository unchanged.

| Template | Suggested filename | Folders under the primary project |
| --- | --- | --- |
| [Single source](../examples/single-source.json) | `Summerof69.json` | `Output` and `Uploads` under `Photography/Summer` |
| [Multiple sources](../examples/multiple-sources.json) | `Festival.json` | `Day01/Online`, `Day02/Online`, `Day03/Online` and `Uploads` under `Photography/Festival` |

The second example combines three days in one Photos folder, `Festival`. All sources share the same destination tree. Each source contributes paths relative to its own source folder. The day and `Online` directories are stripped.

```text
Photography/Festival/             photo/Festival/
├── Day01/Online/A.jpg     →      ├── A.jpg
├── Day02/Online/B.jpg     →      ├── B.jpg
└── Day03/Online/C.jpg     →      └── C.jpg
```

If both `Day01/Online` and `Day02/Online` contain `IMG_0001.jpg`, both claim the same destination. The inventory rejects this collision even if the contents match. Rename one file or use distinct subfolders inside the source folders before initialization.

## Initialize an album

The same scheduler checks apply to a live standalone `init`. Use this command for manually configured albums or deferred initialization. Skip it if `create` already initialized the album.

Each album name and resolved Photos target must be unique across configurations, including those for different projects. `create`, a new `init`, `rename`, `check` and a new `sync` enforce this rule, including in dry-run mode.

Keep all source, upload and Photos folders separate. None may contain another, even across albums. Projects may share a parent directory. For example, `Output` and `Output/Selected` overlap, while `Output` and `Selected` are siblings. Both `create` and a new `init` validate the layout against every album configuration, including those without a manifest. Resolve invalid paths in existing configurations first.

Use the filename without `.json` as the album ID. [Preview initialization](Dry-run.md) first. If the plan matches your expectations, run:

```sh
/bin/python3 /volume1/custom/scripts/sbin/syno_photos.py init --album Summerof69
```

`init` copies the planned files and creates the first manifest. Conflicting contents at the same relative path abort initialization. Never create the manifest manually. Continue with [validation and synchronization](Synchronization.md).

## Remove an album from synchronization

There is no command to remove an album. Remove its configuration from synchronization manually. This does not delete the Photos album or source contents. Handle the associated manifest and its `.bak` backup separately.

[Wiki home](Home.md)
