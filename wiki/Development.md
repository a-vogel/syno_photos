# Development and testing

## Pre-commit checks

The project uses [pre-commit](https://pre-commit.com/) for local code and file checks. From the repository root, install it in your development environment and register the Git hook once per clone:

```sh
python3 -m pip install pre-commit
pre-commit install
```

Start feature branches from `dev`. The `no-commit-to-branch` hook rejects local commits on both `main` and `dev`, including when running all hooks manually on those branches.

The hook checks staged files on each commit. Run `pre-commit run --all-files` to check the entire repository. Some hooks edit files automatically. Review those changes, stage the files again and retry the commit.

The [hook configuration](../.pre-commit-config.yaml) defines the following checks:

| Tool | Checks and settings |
| --- | --- |
| pre-commit-hooks | Enforces a 500 KB limit on newly added files. Checks Python syntax, docstring placement, filename case conflicts, executable shebangs, merge conflicts, YAML and private keys. Fixes byte order marks, mixed line endings, end-of-file newlines and trailing whitespace while preserving Markdown hard breaks. |
| pyupgrade | Updates Python syntax with `--py38-plus`. |
| isort | Sorts imports using the Black profile. |
| Black | Formats Python code. |
| blacken-docs | Formats Python examples in documentation with Black. |
| Flake8 | Uses an 88-character line limit and additionally ignores `E203` and `E701`. |
| Pylint | Uses an 88-character line limit and the project's [Pylint configuration](../.pylintrc). |

The hooks do not run the [automated tests](#automated-tests). Run those separately before committing.

## Updating hooks

Every Monday at 05:17 UTC, the [update workflow](../.github/workflows/pre-commit-autoupdate.yml) checks the latest `dev` configuration. Maintainers can also run it from **Actions → Update pre-commit hooks → Run workflow** on `main`. It skips updates while a maintenance PR is open or when the configuration is current.

A read-only job updates hook revisions and matches the Black dependency of `blacken-docs` to the Black mirror revision. A separate job publishes only `.pre-commit-config.yaml` on `maintenance/pre-commit-autoupdate` and opens a PR against `dev`. It requires **Allow GitHub Actions to create and approve pull requests** in the repository's Actions settings. The workflow never approves or merges a PR.

Review the revisions and the Black pin before approving any pending workflow runs. Check both jobs on the PR and merge manually. If an abandoned maintenance branch blocks a later push, inspect it for outstanding work before deleting it. The workflow never force-pushes.

To update locally on a feature branch, run

```sh
pre-commit autoupdate
python3 tools/sync_black_version.py
python3 tools/sync_black_version.py --check
pre-commit run --all-files
```

Running `pre-commit autoupdate` alone leaves the `black==…` dependency unchanged. If updating by hand, match it to the `black-pre-commit-mirror` revision without a leading `v`. The helper stops on an unexpected configuration layout.

## Publishing the wiki

Edit the Markdown files in `wiki/` in the project repository. The [exporter](../tools/export_wiki.py) generates the GitHub Wiki pages, sidebar and footer. It never stages, commits, pushes or deletes pages. It is a development tool and does not need to be installed on DSM.

### Check a documentation change

Run `python3 -B tools/export_wiki.py --validate` from the project root. This checks the working files, including uncommitted edits, without Git or a wiki clone. The CI job `tests` runs the same check. Update the exporter's menu when adding or renaming a page.

Use inline Markdown links to sibling pages, headings or repository files. For example, `[Setup](Installation.md#requirements)` becomes a wiki link and `[License](../LICENSE)` points to the file on `main`. Use simple Markdown headings with leading hashes. The exporter checks wiki anchors and repository file paths, preserves HTTPS links and skips inline code and fenced code blocks. Check external URLs separately.

To preview a committed local branch with final publication URLs, run:

```sh
python3 -B tools/export_wiki.py --preview dev
```

With a local wiki clone, the preview lists changed files. Without one it validates the rendered pages in memory.

### Update the local wiki clone

After the release merge, update local `main` and the separate wiki clone on `master`. The default wiki location is `../syno_photos.wiki`. To use another location, pass `--wiki-dir "/path/to/wiki clone"` to preview, write or check. The exporter accepts the project's GitHub SSH and HTTPS origins.

```sh
python3 -B tools/export_wiki.py --write
python3 -B tools/export_wiki.py --check
```

Both commands read committed local `main` regardless of the checked-out branch. Writing requires a clean wiki clone. Review any obsolete tracked pages manually before retrying. Each changed file is replaced atomically. Review the wiki diff and run the Markdown checks before committing and pushing separately in the wiki repository.

A successful command exits with 0. Validation failures, export errors and differences in check mode return 1. Invalid arguments return 2.

## Code scanning with CodeQL

GitHub's [default setup](https://docs.github.com/en/code-security/concepts/code-scanning/setup-types) scans Python code and GitHub Actions workflows on pushes to `main` and `dev` and on pull requests from this repository targeting either branch. Pull requests from forks are excluded from this automatic trigger. GitHub also runs weekly scans if a push or pull request triggered a scan within the last 180 days.

Both branches require CodeQL results in addition to the `tests` and `pre-commit` checks. [Code scanning merge protection](https://docs.github.com/en/code-security/concepts/code-scanning/merge-protection) can block a merge for security alerts rated **High** or **Critical** and other alerts rated **Error** in the proposed changes.

Review the CodeQL result under **Checks** on the pull request. Contributors with access can review repository alerts under **Security → Code scanning**. Use the DSM integration tests to verify Btrfs reflinks, permissions and scheduler behavior on the NAS.

## Automated tests

The `tests/` directory contains automated tests for the entire project. Commit tests alongside the code they cover. You can omit this directory when deploying the script to DSM.

GitHub Actions runs the [Tests workflow](../.github/workflows/tests.yml) on every push and whenever a pull request is opened, reopened or updated with new commits. The `tests` and `pre-commit` jobs run in parallel on Ubuntu with Python 3.12. CI verifies the Black pin and checks all files, skipping only the local branch guard. GitHub rulesets protect the branches. View the results in the repository's **Actions** tab or under **Checks** on the pull request.

Run the unit tests from the repository root before committing changes and before each release:

```sh
python3 -B -m unittest discover -s tests -v
```

[Scheduler tests](../tests/test_scheduler.py) simulate DSM command responses. The standard test suites never change real scheduler tasks. Test scheduler writes separately with a dedicated harmless task.

The suite uses the Python standard library and `/bin/sh`. It runs without root privileges or a Synology NAS. [tests/test_cli.py](../tests/test_cli.py) checks exit codes, log formatting, output streams and shell redirection using temporary directories and simulated failures. It does not verify DSM email delivery. [tests/test_settings.py](../tests/test_settings.py) checks the template, both album examples, alternate paths and file validation. [tests/test_locks.py](../tests/test_locks.py) exercises real filesystem locks in temporary directories. [tests/test_rollback.py](../tests/test_rollback.py) checks manifest restoration and interrupted rollbacks with disposable files and journals.

For new features, add tests for expected behavior and failure cases. For bug fixes, add a regression test that reproduces the bug. Group related tests in files named `tests/test_*.py` (for example, `tests/test_planning.py`) and name test methods `test_*` so the command above discovers them automatically. Keep the default suite independent of live albums and NAS data.

### Testing on DSM without a Git clone

Build a test archive from the project root using the generic template. Review the files first and keep private configurations out of the archive.

```sh
tar -czf syno_photos-tests.tar.gz README.md LICENSE syno_photos.json examples/single-source.json examples/multiple-sources.json syno_photos.py setup_syno_photos.py _syno_photos/*.py tests/*.py .pre-commit-config.yaml tools/*.py
```

The two example JSON files, hook configuration and Black helper are required by the unit tests. On macOS, use `shasum -a 256 syno_photos-tests.tar.gz` to obtain the checksum. On DSM, use `sha256sum syno_photos-tests.tar.gz`.

Transfer the archive to a separate, trusted test directory on DSM. Verify its SHA-256 checksum against the local copy. Extract it into an empty directory outside the live installation, photo libraries and synchronization roots. From the extracted project root run:

```sh
/bin/python3 -B -m unittest discover -s tests -v
```

Use an unprivileged account when possible. The tests use temporary directories and do not require a Git checkout, the installed settings file or an active scheduled task. They exercise the bundled code. Btrfs operations and DSM ACL behavior still need separate integration tests with disposable data.

### Optional DSM integration tests

Use an isolated build directly under `/volume1/custom/test/` and dedicated test shares `/volume1/SynoPhotosTestA` and `/volume1/SynoPhotosTestB`. The three roots must have different device IDs on the same Btrfs filesystem. Run as root from the extracted build only. These tests write synthetic data and exercise real filesystem operations.

```sh
/bin/python3 -B -m tests.dsm_setup
/bin/python3 -B -m tests.dsm_transactions
```

The suites exercise setup, initialization, overlapping paths, synchronization, reflinks, quarantine, rollback and cleanup. [Native rename tests](../tests/dsm_setup.py) also cover a round trip, a destination created just before the move and recovery after a child process exits between configuration and manifest updates. The child exits with 77 intentionally. The suite itself should exit with 0. [Portable rename tests](../tests/test_rename.py) simulate scheduler failures and interruptions at individual write boundaries.

### Shared Space checks

Use a separate test configuration, synthetic media and a dedicated harmless task. In a manual test on DSM 7.4.1 with Synology Photos 1.9.1, the folder and image inodes survived both renames. Image sizes and SHA-256 hashes stayed unchanged. The script paused and restored the test task each time. The final sync preview planned no media operations.

For the [quarantine visibility check](Installation.md#quarantine-directories), a synthetic JPEG was copied into a test subfolder under a hidden filename without an extension. This simulated the naming scheme without a live transaction. Neither user saw the file in Photos. The filename may have prevented indexing, so this test cannot establish whether permissions alone would block access.

Both users could open a separate control JPEG with a normal filename. Only the administrator could download it. This difference concerns the control image alone.

### Cleaning up test data

Verify the test paths, file identities and checksums before removing synthetic media. Check for pending journals and active processes first. DSM may leave index and preview data in `@eaDir`. Leave these files to DSM and remove the remaining disposable parent folder through the DSM interface. Verify that only the intended test roots are gone.

[Wiki home](Home.md)
