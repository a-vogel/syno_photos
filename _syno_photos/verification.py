"""Album-level verification decisions for one locked synchronization."""

import logging
from itertools import chain
from time import time_ns as now_ns

from . import verification_cache as cache
from .inventory import inventory_sync_state

GUARD_NS = 2_000_000_000
HOUR_NS = 3_600_000_000_000


def _stable(sources, photos, started):
    """Exclude files whose last status change was too close to the scan."""
    return all(
        0 < item["ctime_ns"] < started - GUARD_NS
        for files in chain(sources.values(), (photos,))
        for item in files.values()
    )


def _matches(manifest, sources, photos):
    """Only reuse hashes for exact, one-to-one pairs with the recorded owner."""
    entries = manifest["files"]
    if entries.keys() != photos.keys() or sum(map(len, sources.values())) != len(
        entries
    ):
        return False
    for name, entry in entries.items():
        source = sources.get(entry["source_id"], {}).get(name)
        if source is None or source["mtime_ns"] != entry["mtime_ns"]:
            return False
        for item in (source, photos[name]):
            if (
                item["size"] != entry["size"]
                or item.get("sha256", entry["sha256"]) != entry["sha256"]
            ):
                return False
    return True


def _cached_inventory(config, manifest, record):
    sources, photos = inventory_sync_state(config, manifest, metadata_only=True)
    if (
        not _stable(sources, photos, record["last_full_check_ns"])
        or not _matches(manifest, sources, photos)
        or cache.snapshot(config, manifest, sources, photos) != record["snapshot"]
    ):
        return None
    for name, entry in manifest["files"].items():
        sources[entry["source_id"]][name]["sha256"] = entry["sha256"]
        photos[name]["sha256"] = entry["sha256"]
    return sources, photos


class VerificationRun:
    """Defer publication until the complete run succeeds."""

    def __init__(self, policy, force):
        self.adaptive = policy.mode == "adaptive"
        self.interval = policy.full_check_interval_hours * HOUR_NS
        self.force = force
        self.pending = {}
        self.hits = 0
        logging.info("Verification mode: %s", "full" if force else policy.mode)

    def scan(self, config, manifest):
        """Use a fresh snapshot or fall back to a full scan of this album."""
        album_id = config["config_path"].stem
        started = now_ns()
        if self.adaptive and not self.force:
            record = cache.load(album_id)
            if record and 0 <= started - record["last_full_check_ns"] < self.interval:
                result = _cached_inventory(config, manifest, record)
                if result is not None:
                    self.hits += 1
                    return result

        sources, photos = inventory_sync_state(config, manifest)
        if (
            self.adaptive
            and _stable(sources, photos, started)
            and _matches(manifest, sources, photos)
        ):
            # Bind the time to the start of the actual read, never to a later stat.
            self.pending[album_id] = (
                cache.snapshot(config, manifest, sources, photos),
                started,
            )
        return sources, photos

    def before_transaction(self, prepared):
        """Retire affected records before the first durable transaction step."""
        for album in prepared:
            plan = album["plan"]
            if (
                plan["manifest"] != album["manifest"]
                or plan["copy_to_photos"]
                or plan["copy_to_uploads"]
                or plan["delete_from_photos"]
            ):
                album_id = album["config"]["config_path"].stem
                self.pending.pop(album_id, None)
                cache.invalidate_if_present(album_id)

    def finish(self):
        """Cache only fully read, unchanged albums after successful completion."""
        for album_id, (state, started) in self.pending.items():
            cache.save(album_id, state, started)
