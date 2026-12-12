"""Versioned runtime store, shared by installer and stable dispatchers (Windows)."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

FILES = ("agent-notify.py", "agent_notify_native.py", "agent-toast.exe")
BRIDGE_FILES = FILES + ("agent_notify_acpx.mjs",)


def release_inventory(format_number):
    if type(format_number) is not int:
        raise StoreError("Invalid runtime release format")
    if format_number == 1:
        return FILES
    if format_number == 2:
        return BRIDGE_FILES
    raise StoreError("Unsupported runtime release format")
BOOTSTRAP = ("agent-notify.py", "agent_notify_native.py", "_agent_runtime.py")
MARKER = "agent-notifier-install.json"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9]+(?:[.-][a-z0-9]+)*)?")
HASH = re.compile(r"[0-9a-f]{64}")


class StoreError(ValueError):
    pass


def safe(path: Path) -> Path:
    path = path.absolute()
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise StoreError("Reparse point in runtime path")
    return path


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise StoreError("Duplicate runtime metadata property")
        result[key] = value
    return result


def read_json(path: Path):
    path = safe(path)
    with path.open("rb") as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise StoreError("Oversized runtime metadata")
    obj = json.loads(data, object_pairs_hook=unique_object)
    if not isinstance(obj, dict):
        raise StoreError("Invalid runtime metadata")
    return obj


def hash_file(path: Path):
    with safe(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def version_name(value):
    if not isinstance(value, str) or len(value) > 64 or not VERSION.fullmatch(value):
        raise StoreError("Invalid version identifier")
    return value


def validate_hashes(directory: Path, names, hashes):
    if not isinstance(hashes, dict) or set(hashes) != set(names):
        raise StoreError("Invalid file inventory")
    for name in names:
        expected = hashes[name]
        if not isinstance(expected, str) or not HASH.fullmatch(expected):
            raise StoreError("Invalid file checksum")
        if hash_file(directory / name) != expected:
            raise StoreError("Runtime integrity check failed: " + name)


def verify_root(root: Path, entry: str | None = None):
    root = safe(root)
    marker = read_json(root / MARKER)
    if set(marker) != {"format", "bootstrap"} or type(marker["format"]) is not int or marker["format"] != 1:
        raise StoreError("Unsupported runtime installation")
    if entry is None:
        validate_hashes(root / "bin", BOOTSTRAP, marker["bootstrap"])
    else:
        # A dispatcher executes only its own bootstrap and the helper.
        # The other stable entrypoint may still be legacy during adoption.
        if entry not in BOOTSTRAP[:2]:
            raise StoreError("Invalid dispatcher entry")
        inventory = marker["bootstrap"]
        if not isinstance(inventory, dict) or set(inventory) != set(BOOTSTRAP):
            raise StoreError("Invalid bootstrap inventory")
        if any(not isinstance(v, str) or not HASH.fullmatch(v) for v in inventory.values()):
            raise StoreError("Invalid bootstrap checksum")
        names = (entry, "_agent_runtime.py")
        validate_hashes(root / "bin", names, {n: inventory[n] for n in names})
    for name in ("releases", "notification-state"):
        if not safe(root / name).is_dir():
            raise StoreError("Incomplete installation")
    return root


def verify_release(root: Path, version: str):
    version = version_name(version)
    release = safe(root / "releases" / version)
    metadata = read_json(release / "manifest.json")
    if set(metadata) != {"format", "version", "files"} or metadata["version"] != version:
        raise StoreError("Invalid release manifest")
    names = release_inventory(metadata["format"])
    directory = safe(release / "bin")
    if {p.name for p in directory.iterdir()} != set(names):
        raise StoreError("Unexpected release files")
    if {p.name for p in release.iterdir()} != {"bin", "manifest.json"}:
        raise StoreError("Unexpected release entries")
    validate_hashes(directory, names, metadata["files"])
    return release, metadata


def pointer(root: Path):
    path = safe(root / "current.json")
    try:
        obj = read_json(path)
    except FileNotFoundError:
        return {"generation": 0, "current": None, "previous": None}
    if set(obj) != {"generation", "current", "previous"}:
        raise StoreError("Invalid activation pointer")
    if type(obj["generation"]) is not int or obj["generation"] < 1:
        raise StoreError("Invalid activation generation")
    version_name(obj["current"])
    if obj["previous"] is not None:
        version_name(obj["previous"])
        if obj["previous"] == obj["current"]:
            raise StoreError("Duplicate activation versions")
    return obj


def active_release(root: Path, entry: str | None = None):
    root = verify_root(root, entry)
    current = pointer(root)["current"]
    if current is None:
        raise StoreError("No runtime has been activated")
    release, _ = verify_release(root, current)
    return release


def atomic_json(path: Path, obj):
    path = safe(path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pointer-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write((json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        # Short-lived readers on Windows can briefly hold a sharing lock.
        for attempt in range(10):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(.025 * (attempt + 1))
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


@contextmanager
def file_lock(path: Path):
    import msvcrt
    with safe(path).open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)

@contextmanager
def locked(root: Path):
    root = verify_root(root)
    with file_lock(root / "install.lock"):
        # A bootstrap migration can change the helper/marker between the
        # first check and acquisition. Never mutate a partially migrated root.
        yield verify_root(root)