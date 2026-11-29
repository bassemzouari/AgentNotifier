"""Verify and install an extracted, trusted AgentNotifier distribution.

No hooks, registry registration, scheduler, PATH edits or downloads.
Verify the published archive digest before extraction or execution.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

import runtime_manager as manager
import runtime_store as store

SOURCE = Path(__file__).resolve().parents[1]
MANIFEST = "distribution.json"
# Exact allowlist, shared by packager and verifier. No local state/configuration.
LEGACY_FILES = (
    "README.md", "CHANGELOG.md", "SECURITY.md", "pyproject.toml",
    "adapters/hooks.json", "adapters/opencode.js.template",
    "bin/agent-notify.py", "bin/agent_notify_native.py", "bin/agent-toast.exe",
    "docs/acceptance.md", "docs/architecture.md", "docs/detached-acpx.md",
    "docs/legacy-migration.md", "docs/native-configuration.md", "docs/roadmap.md",
    "docs/toast-identity.md", "docs/versioned-runtime.md", "docs/portable-installation.md",
    "platforms/windows/agent-toast.cs",
    "scripts/build_toast.py", "scripts/configure_native.py",
    "scripts/configure_toast_identity.py", "scripts/migrate_legacy.py",
    "scripts/plan_recovery_task.py", "scripts/runtime_dispatch.py",
    "scripts/runtime_manager.py", "scripts/runtime_store.py",
    "scripts/portable_install.py",
)

# New distributions carry the license and notice. The released v0.6 archive
# remains independently verifiable under its original exact inventory.
LEGAL_FILES = ("LICENSE", "NOTICE")
FILES = LEGACY_FILES + LEGAL_FILES


def archive_inventory(format_number, version):
    if type(format_number) is not int:
        raise store.StoreError("Invalid distribution format")
    if format_number == 1 and version == "0.6.0-rc.1":
        return LEGACY_FILES
    if format_number == 2:
        return FILES
    raise store.StoreError("Unsupported distribution format or version")


def verify_bundle(source: Path):
    source = store.safe(source)
    obj = store.read_json(source / MANIFEST)
    if (set(obj) != {"format", "version", "commit", "platform", "files"}
            or type(obj["format"]) is not int or obj["format"] != 2
            or obj["platform"] != "windows-x64"
            or not isinstance(obj["commit"], str)
            or not re.fullmatch(r"[0-9a-f]{40}", obj["commit"])):
        raise store.StoreError("Invalid distribution metadata")
    store.version_name(obj["version"])
    store.validate_hashes(source, FILES, obj["files"])
    return obj


def dependencies(source: Path):
    if os.name != "nt" or platform.machine().lower() not in ("amd64", "x86_64"):
        raise store.StoreError("This distribution requires x64 Windows")
    if sys.version_info < (3, 12):
        raise store.StoreError("Python 3.12 or newer is required")
    helper = source / "bin/agent-toast.exe"
    # Actual non-notifying execution, not merely file presence.
    p = subprocess.run([str(helper), "--preview", "AgentNotifier", "Dependency check"],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode or 'ms-settings:notifications' not in p.stdout:
        raise store.StoreError("Windows toast helper dependency check failed")
    return {"python": platform.python_version(), "helper_preview": True,
            "acpx_available": bool(shutil.which("acpx.cmd")),
            "node_available": bool(shutil.which("node.exe")),
            "native_agent_clis": {name: bool(shutil.which(exe)) for name, exe in (
                ("claude", "claude.exe"), ("copilot", "copilot.exe"),
                ("opencode", "opencode.cmd"), ("antigravity", "agy.exe"))}}


def bootstrap_matches(root, source):
    expected = {
        name: store.hash_file(source / "scripts/runtime_dispatch.py")
        for name in store.BOOTSTRAP[:2]
    }
    expected["_agent_runtime.py"] = store.hash_file(source / "scripts/runtime_store.py")
    if store.read_json(root / store.MARKER)["bootstrap"] != expected:
        raise store.StoreError("Bootstrap differs; explicit compatibility migration required")


@contextmanager
def verified_snapshot(source):
    # Use one manifest and validate the copied bytes against it. A modification
    # of the extracted tree after verification cannot silently enter staging.
    # The temp directory is private to the current user, not an isolation
    # boundary against other malicious processes running as that same user.
    source = store.safe(source)
    manifest = verify_bundle(source)
    with tempfile.TemporaryDirectory(prefix="agent-notifier-verified-") as directory:
        snapshot = Path(directory)
        for name in FILES:
            target = snapshot / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(store.safe(source / name), target)
        store.validate_hashes(snapshot, FILES, manifest["files"])
        yield snapshot, manifest


def inspect(root, snapshot, manifest):
    dep = dependencies(snapshot)
    if root.exists():
        store.verify_root(root)
        bootstrap_matches(root, snapshot)
        state = manager.status(root)
        operation = "stage"
    else:
        if not root.parent.is_dir():
            raise store.StoreError("Installation parent must already exist")
        state = None
        operation = "install"
    return {"operation": operation, "version": manifest["version"],
            "commit": manifest["commit"], "dependencies": dep, "runtime": state,
            "external_configuration": "unchanged"}


def plan(root, source=SOURCE):
    root = store.safe(root)
    with verified_snapshot(source) as (snapshot, manifest):
        return inspect(root, snapshot, manifest)


def preserve_legal(root, snapshot, manifest):
    legal = store.safe(root / "legal")
    legal.mkdir(exist_ok=True)
    target = store.safe(legal / manifest["version"])
    expected = {name: manifest["files"][name] for name in LEGAL_FILES}
    if target.exists():
        if {item.name for item in target.iterdir()} != set(LEGAL_FILES):
            raise store.StoreError("Existing legal inventory differs")
        store.validate_hashes(target, LEGAL_FILES, expected)
        return
    with tempfile.TemporaryDirectory(prefix=".legal-", dir=legal) as directory:
        candidate = Path(directory) / "notices"
        candidate.mkdir()
        for name in LEGAL_FILES:
            shutil.copyfile(snapshot / name, candidate / name)
        store.validate_hashes(candidate, LEGAL_FILES, expected)
        os.rename(candidate, target)


def install(root, source=SOURCE):
    root = store.safe(root)
    with verified_snapshot(source) as (snapshot, manifest):
        proposal = inspect(root, snapshot, manifest)
        if proposal["operation"] != "install":
            raise store.StoreError("Install requires a new root; use stage for upgrades")
        temp = Path(tempfile.mkdtemp(prefix=".agent-notifier-portable-", dir=root.parent))
        try:
            candidate = temp / "runtime"
            manager.initialize(candidate, snapshot)
            preserve_legal(candidate, snapshot, manifest)
            manager.stage(candidate, proposal["version"], snapshot)
            manager.activate(candidate, proposal["version"], 0)
            bootstrap_matches(candidate, snapshot)
            store.active_release(candidate)
            os.rename(candidate, root)
        finally:
            shutil.rmtree(temp)
        return {"installed": True, "version": proposal["version"], "root": str(root)}


def stage(root, source=SOURCE):
    root = store.safe(root)
    with verified_snapshot(source) as (snapshot, manifest):
        proposal = inspect(root, snapshot, manifest)
        if proposal["operation"] != "stage":
            raise store.StoreError("No existing managed runtime; use install")
        preserve_legal(root, snapshot, manifest)
        result = manager.stage(root, proposal["version"], snapshot)
        return {**result, "activated": False, "current": store.pointer(root)["current"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("operation", choices=("plan", "install", "stage"))
    a = parser.parse_args()
    try:
        result = {"plan": plan, "install": install, "stage": stage}[a.operation](a.root)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, store.StoreError)
                          else type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
