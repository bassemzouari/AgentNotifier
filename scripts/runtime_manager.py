"""Stage and atomically select local AgentNotifier builds in an isolated installation."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from runtime_store import (
    BOOTSTRAP, FILES, MARKER, StoreError, atomic_json, hash_file, locked,
    pointer, safe, verify_release, verify_root, version_name, release_inventory,
)

SOURCE = Path(__file__).resolve().parents[1]


def initialize(root: Path, source: Path | None = None):
    source = safe(SOURCE if source is None else source)
    root = safe(root)
    if root.exists():
        verify_root(root)
        return {"initialized": False}
    if not root.parent.is_dir():
        raise StoreError("Installation parent must already exist")
    temp = Path(tempfile.mkdtemp(prefix=".agent-notifier-init-", dir=root.parent))
    try:
        for directory in ("bin", "releases", "notification-state"):
            (temp / directory).mkdir()
        for name in BOOTSTRAP[:2]:
            shutil.copyfile(source / "scripts/runtime_dispatch.py", temp / "bin" / name)
        shutil.copyfile(source / "scripts/runtime_store.py", temp / "bin/_agent_runtime.py")
        atomic_json(temp / MARKER, {
            "format": 1,
            "bootstrap": {name: hash_file(temp / "bin" / name) for name in BOOTSTRAP},
        })
        verify_root(temp)
        # Windows rename refuses an existing destination. Never replace a home.
        os.rename(temp, root)
    finally:
        if temp.exists():
            shutil.rmtree(temp)
    return {"initialized": True}


def require_release_support(root, release_format):
    release_inventory(release_format)
    if release_format == 2:
        # The installed dispatcher must load the qualified new helper, not
        # merely a newer manager that can inspect a format the helper rejects.
        if hash_file(root / "bin/_agent_runtime.py") != hash_file(SOURCE / "scripts/runtime_store.py"):
            raise StoreError("Bootstrap inventory migration required")


def stage(root: Path, version: str, source: Path = SOURCE, release_format=1):
    version = version_name(version)
    with locked(root) as root:
        names = release_inventory(release_format)
        require_release_support(root, release_format)
        target = safe(root / "releases" / version)
        source = safe(source)
        temp = Path(tempfile.mkdtemp(prefix=".stage-", dir=root / "releases"))
        try:
            (temp / "bin").mkdir()
            for name in names:
                original = safe(source / "bin" / name)
                shutil.copyfile(original, temp / "bin" / name)
            manifest = {
                "format": release_format,
                "version": version,
                "files": {name: hash_file(temp / "bin" / name) for name in names},
            }
            atomic_json(temp / "manifest.json", manifest)
            if target.exists():
                _, existing = verify_release(root, version)
                if existing != manifest:
                    raise StoreError("Version already staged with different contents")
                return {"version": version, "staged": False}
            os.rename(temp, target)
            verify_release(root, version)
            return {"version": version, "staged": True}
        finally:
            if temp.exists():
                shutil.rmtree(temp)


def activate(root: Path, version: str, expected_generation: int):
    version = version_name(version)
    with locked(root) as root:
        old = pointer(root)
        if old["generation"] != expected_generation:
            raise StoreError("Activation generation changed; inspect status")
        _, manifest = verify_release(root, version)
        require_release_support(root, manifest["format"])
        if old["current"] == version:
            return old
        # Ensure rollback target remains intact before changing the pointer.
        if old["current"] is not None:
            verify_release(root, old["current"])
        new = {"generation": old["generation"] + 1,
               "current": version, "previous": old["current"]}
        atomic_json(root / "current.json", new)
        return new


def rollback(root: Path, expected_generation: int):
    with locked(root) as root:
        old = pointer(root)
        if old["generation"] != expected_generation:
            raise StoreError("Activation generation changed; inspect status")
        if old["previous"] is None:
            raise StoreError("No previous runtime to restore")
        _, manifest = verify_release(root, old["previous"])
        require_release_support(root, manifest["format"])
        # A damaged current release must not prevent returning to a verified one.
        new = {"generation": old["generation"] + 1,
               "current": old["previous"], "previous": old["current"]}
        atomic_json(root / "current.json", new)
        return new


def status(root: Path):
    root = verify_root(root)
    result = pointer(root)
    releases = {}
    for path in sorted((root / "releases").iterdir()):
        if not path.name.startswith(".stage-"):
            try:
                _, manifest = verify_release(root, path.name)
                require_release_support(root, manifest["format"])
                releases[path.name] = "verified"
            except (OSError, ValueError, KeyError, TypeError):
                releases[path.name] = "invalid"
    result["releases"] = releases
    result["active_valid"] = releases.get(result["current"]) == "verified"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("status")
    p = sub.add_parser("stage")
    p.add_argument("version")
    p.add_argument("--release-format",type=int,choices=(1,2),default=1)
    p = sub.add_parser("activate")
    p.add_argument("version")
    p.add_argument("--expect-generation", type=int, required=True)
    p = sub.add_parser("rollback")
    p.add_argument("--expect-generation", type=int, required=True)
    a = parser.parse_args()
    try:
        if a.command == "init":
            result = initialize(a.root)
        elif a.command == "stage":
            result = stage(a.root, a.version, release_format=a.release_format)
        elif a.command == "activate":
            result = activate(a.root, a.version, a.expect_generation)
        elif a.command == "rollback":
            result = rollback(a.root, a.expect_generation)
        else:
            result = status(a.root)
        print(json.dumps(result))
        return 0 if a.command != "status" or result["current"] is None or result["active_valid"] else 1
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, StoreError)
                          else type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
