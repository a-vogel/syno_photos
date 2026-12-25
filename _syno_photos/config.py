"""Config implementation."""

import json
import logging

from . import settings
from .common import (
    VERSION,
    SynoPhotosError,
    failure_code,
)
from .exit_codes import ExitCode, warn
from .filesystem import (
    checked_child_directory,
    checked_photos_target,
    checked_project,
    checked_relative_directory,
    safe_component,
    validate_data_volume,
)
from .manifests import (
    get_manifest_path,
    load_validated_manifest,
)


def read_config_file(path):
    """Read an album configuration JSON object from disk."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise SynoPhotosError(f"Cannot read configuration {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise SynoPhotosError("JSON root must be an object: " + str(path))

    return data


def validate_album_metadata(data):
    """Validate the configuration version and return its safe album name."""
    if data.get("version") != VERSION:
        raise SynoPhotosError("Unsupported configuration version.")

    name = safe_component(data.get("name"), "Album name")

    return name


def validate_photos_target(data):
    """Resolve and validate the configured Photos album directory."""
    return checked_photos_target(data.get("photos_target"))


def validate_source(spec, kind):
    """Resolve a configured project and its relative source directory."""
    if not isinstance(spec, dict):
        raise SynoPhotosError(f"Invalid {kind} source description.")

    project = checked_project(spec.get("project"), kind + ".project")

    source = checked_relative_directory(
        project, spec.get("source_folder"), kind + ".source_folder"
    )

    return {
        "kind": kind,
        "project": project,
        "source": source,
    }


def validate_primary_source(spec):
    """Validate the primary source and its sibling upload directory."""
    item = validate_source(spec, "primary")

    upload = checked_child_directory(
        item["project"], spec.get("upload_folder"), "primary.upload_folder"
    )

    if upload == item["source"]:
        raise SynoPhotosError("Source and upload directories are identical.")

    item["upload"] = upload

    return item


def validate_secondary_sources(data, primary):
    """Validate optional secondary sources and reject duplicate paths."""
    secondary = data.get("secondary", [])

    if not isinstance(secondary, list):
        raise SynoPhotosError("secondary must be a list.")

    primary_path = primary["source"]
    seen_paths = {primary_path}

    result = []

    for index, spec in enumerate(secondary, start=1):
        item = validate_source(spec, f"secondary[{index}]")

        source_path = item["source"]

        if source_path in seen_paths:
            raise SynoPhotosError(f"Duplicate source directory: {source_path}")

        seen_paths.add(source_path)
        result.append(item)

    return result


@failure_code(ExitCode.ERROR_CONFIG)
def load_config(path):
    """Load and validate one album configuration file."""
    data = read_config_file(path)

    name = validate_album_metadata(data)
    target = validate_photos_target(data)

    primary = data.get("primary")

    if not isinstance(primary, dict):
        raise SynoPhotosError(name + ": primary is missing or invalid.")

    primary_source = validate_primary_source(primary)

    sources = [primary_source]

    sources.extend(validate_secondary_sources(data, primary_source))
    for folder in (
        target,
        primary_source["upload"],
        *(item["source"] for item in sources),
    ):
        if ".syno_photos_quarantine" in folder.parts:
            raise SynoPhotosError("Album paths cannot include a quarantine.")
    validate_data_volume(
        target, primary_source["upload"], *(item["source"] for item in sources)
    )

    return {
        "name": name,
        "target": target,
        "sources": sources,
        "config_path": path,
    }


@failure_code(ExitCode.ERROR_CONFIG)
def discover_configs(warn_empty=True):
    """Return configured album JSON files in stable path order."""
    if not settings.current.album_config_dir.is_dir():
        raise SynoPhotosError(
            "Configuration directory does not exist: "
            + str(settings.current.album_config_dir)
        )

    configs = sorted(settings.current.album_config_dir.glob("*.json"))

    if warn_empty and not configs:
        warn(ExitCode.WARN_NO_CONFIG, "No album configurations found.")

    return configs


def _reserve(name, target, names, targets):
    if name in names:
        raise SynoPhotosError("Duplicate album name: " + name)
    if target in targets:
        raise SynoPhotosError(f"Duplicate Photos target: {target}")
    names.add(name)
    targets.add(target)


@failure_code(ExitCode.ERROR_CONFIG)
def album_identities(others):
    """Read reserved names and targets without requiring manifests."""
    names, targets = set(), set()
    for path in others:
        data = read_config_file(path)
        _reserve(
            validate_album_metadata(data), validate_photos_target(data), names, targets
        )
    return names, targets


@failure_code(ExitCode.ERROR_CONFIG)
def validate_new_album(candidate, others):
    """Check all album paths before creation or first init, without manifests."""
    configs = [candidate]
    names, targets = set(), set()
    _reserve(candidate["name"], candidate["target"], names, targets)
    for path in others:
        existing = load_config(path)
        _reserve(existing["name"], existing["target"], names, targets)
        configs.append(existing)
    validate_directory_layout(configs)


@failure_code(ExitCode.ERROR_DIRECTORY)
def validate_directory_layout(configs):
    """Keep source, upload and Photos trees disjoint within and across albums."""
    seen = []
    for cfg in configs:
        paths = [cfg["target"], cfg["sources"][0]["upload"]]
        paths.extend(item["source"] for item in cfg["sources"])
        for path in paths:
            for name, other in seen:
                if path == other or path in other.parents or other in path.parents:
                    raise SynoPhotosError(
                        f"Overlapping directories: {name} ({other}) and "
                        f"{cfg['name']} ({path})"
                    )
            seen.append((cfg["name"], path))


@failure_code(ExitCode.ERROR_CONFIG)
def validate_all_configs():
    """Validate every configured album and its existing manifest."""
    configs = discover_configs()

    validated = []
    album_names = set()
    target_paths = set()

    errors = []

    for path in configs:
        logging.info("Checking configuration: %s", path)

        try:
            cfg = load_config(path)

            _reserve(cfg["name"], cfg["target"], album_names, target_paths)

            manifest = load_validated_manifest(cfg)

            logging.info("Manifest valid: %s", get_manifest_path(cfg))

            logging.info("Manifest files: %d", len(manifest["files"]))

            validated.append(cfg)

            logging.info("Album: %s", cfg["name"])
            logging.info("Photos target: %s", cfg["target"])

            for source in cfg["sources"]:
                logging.info("%s source: %s", source["kind"], source["source"])

                if "upload" in source:
                    logging.info("Upload directory: %s", source["upload"])

        except SynoPhotosError as exc:
            errors.append(exc)

            logging.error("Configuration validation failed: %s", exc)

    if errors:
        raise SynoPhotosError(
            f"{len(errors)} configuration(s) failed validation.", errors[0].code
        )

    validate_directory_layout(validated)
    logging.info("%d configuration(s) successfully checked.", len(validated))

    return validated
