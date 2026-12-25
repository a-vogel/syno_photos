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

**After running `pre-commit autoupdate`**, manually update the `black==…` entry under `additional_dependencies` for `blacken-docs` to match the `rev` of `black-pre-commit-mirror` in [.pre-commit-config.yaml](../.pre-commit-config.yaml). This keeps Python files and documentation examples on the same Black version.

The hooks do not run the [automated tests](#automated-tests). Run those separately before committing.

## Automated tests

The `tests/` directory contains automated tests for the entire project. Commit tests alongside the code they cover. You can omit this directory when deploying the script to DSM.

GitHub Actions runs the [Tests workflow](../.github/workflows/tests.yml) on every push and whenever a pull request is opened, reopened or updated with new commits. The `tests` and `pre-commit` jobs run in parallel on Ubuntu with Python 3.12. CI checks all files, skipping only the local branch guard. GitHub rulesets protect the branches. View the results in the repository's **Actions** tab or under **Checks** on the pull request.

Run the unit tests from the repository root before committing changes and before each release:

```sh
python3 -B -m unittest discover -s tests -v
```

The suite uses the Python standard library and `/bin/sh`. It runs without root privileges or a Synology NAS. [tests/test_cli.py](../tests/test_cli.py) checks exit codes, log formatting, output streams and shell redirection using temporary directories and simulated failures. It does not verify DSM email delivery. [tests/test_settings.py](../tests/test_settings.py) checks the template, both album examples, alternate paths and file validation. [tests/test_locks.py](../tests/test_locks.py) exercises real filesystem locks in temporary directories. [tests/test_rollback.py](../tests/test_rollback.py) checks manifest restoration and interrupted rollbacks with disposable files and journals.

For new features, add tests for expected behavior and failure cases. For bug fixes, add a regression test that reproduces the bug. Group related tests in files named `tests/test_*.py` (for example, `tests/test_planning.py`) and name test methods `test_*` so the command above discovers them automatically. Keep the default suite independent of live albums and NAS data.

### Testing on DSM without a Git clone

Build a test archive from the project root using the generic template. Review the files first and keep private configurations out of the archive.

```sh
tar -czf syno_photos-tests.tar.gz README.md LICENSE syno_photos.json examples/single-source.json examples/multiple-sources.json syno_photos.py setup_syno_photos.py _syno_photos/*.py tests/*.py
```

The two example JSON files are required by the unit tests. On macOS, use `shasum -a 256 syno_photos-tests.tar.gz` to obtain the checksum. On DSM, use `sha256sum syno_photos-tests.tar.gz`.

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

The suites exercise repeated setup, rejection of overlapping directories before creation and initialization, initialization, validation, synchronization, reflinks, quarantine, rollback and cleanup. SMB access and Photos visibility require separate checks.

[Wiki home](Home.md)
