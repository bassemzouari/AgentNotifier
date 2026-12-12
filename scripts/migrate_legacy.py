"""Prepare and adopt a legacy notification runtime without moving its state or hooks.

Ordinary adoption requires quiescent sessions. Observer-compatible adoption
allows persistent servers to remain open for this known, shared-state runtime.
"""
from __future__ import annotations

import argparse
import ast
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

import configure_native as config
import runtime_manager as manager
import runtime_store as store

JOURNAL = "notification-state/runtime-migration"
LEGACY = "0.0.0-legacy"
SOURCE = manager.SOURCE
RESERVED = ("releases", "current.json", store.MARKER, "install.lock", "bin/_agent_runtime.py")
ENTRYPOINTS = store.FILES[:2]


def legacy_paths(root):
    root = store.safe(root)
    if not root.is_dir():
        raise store.StoreError("Legacy root does not exist")
    for name in store.FILES:
        if not store.safe(root / "bin" / name).is_file():
            raise store.StoreError("Missing legacy runtime file")
    db = store.safe(root / "notification-state/tasks.sqlite3")
    if not db.is_file():
        raise store.StoreError("Missing legacy database")
    return root, db


def quiet_database(db):
    # A read-only snapshot check is necessary but not sufficient for quiescence.
    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)
    try:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise store.StoreError("Legacy database integrity check failed")
        if conn.execute("SELECT COUNT(*) FROM tasks WHERE ended IS NULL").fetchone()[0]:
            raise store.StoreError("Unfinished wrapped tasks; inspect and resolve before migration")
        if conn.execute("SELECT COUNT(*) FROM native_sessions WHERE active=1").fetchone()[0]:
            raise store.StoreError("Active native turns; close sessions normally before migration")
    finally:
        conn.close()


def plan(root):
    root, db = legacy_paths(root)
    quiet_database(db)
    for name in ENTRYPOINTS:
        adapt_legacy(name, (root / "bin" / name).read_bytes())
    collisions = [name for name in RESERVED if store.safe(root / name).exists()]
    if store.safe(root / JOURNAL).exists():
        collisions.append(JOURNAL)
    return {"ready": not collisions, "collisions": collisions,
            "legacy_files": {name: store.hash_file(root / "bin" / name) for name in store.FILES},
            "state_preserved_in_place": True, "requires_quiescent_sessions": True}


def snapshot(db, destination):
    # A consistent SQLite backup, not a raw copy of a possibly WAL-mode file.
    destination.touch(exist_ok=False)
    config.protect_copy(db, destination)
    src = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)
    try:
        dst = sqlite3.connect(destination)
        try:
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise store.StoreError("Database backup verification failed")
        finally:
            dst.close()
    finally:
        src.close()


def adapt_legacy(name, raw):
    if name not in ENTRYPOINTS:
        return raw
    # Accept only the known legacy database declarations. Preserve everything
    # else, including line endings, and never infer a transformation.
    anchors = {
        "agent-notify.py": b'DB = ROOT / "notification-state" / "tasks.sqlite3"',
        "agent_notify_native.py": b'DB=ROOT/"notification-state/tasks.sqlite3"',
    }
    anchor = anchors[name]
    tree = ast.parse(raw, filename=name)
    db_stores = [node for node in ast.walk(tree)
                 if isinstance(node, ast.Name) and node.id == "DB"
                 and isinstance(node.ctx, ast.Store)]
    assignments = [node for node in tree.body if isinstance(node, ast.Assign)
                   and len(node.targets) == 1
                   and isinstance(node.targets[0], ast.Name)
                   and node.targets[0].id == "DB"]
    if (len(db_stores) != 1 or len(assignments) != 1
            or raw.count(anchor) != 1):
        raise store.StoreError("Unsupported legacy state declaration: " + name)
    node = assignments[0]
    if (node.lineno != node.end_lineno or node.col_offset != 0
            or raw.splitlines()[node.lineno - 1] != anchor
            or ast.dump(node.value) != ast.dump(ast.parse(anchor).body[0].value)):
        raise store.StoreError("Unsupported legacy state declaration: " + name)
    # ROOT is the release directory: installation/releases/version.
    # Direct scoped hooks and the dispatcher must agree regardless of env.
    replacement = b'DB = ROOT.parent.parent / "notification-state" / "tasks.sqlite3"'
    result = raw.replace(anchor, replacement, 1)
    compile(result, name, "exec")
    return result


def prepare(root, version, source=SOURCE, release_format=2):
    version = store.version_name(version)
    if version == LEGACY:
        raise store.StoreError("Legacy version name is reserved")
    root, db = legacy_paths(root)
    info = plan(root)
    if not info["ready"]:
        raise store.StoreError("Migration already prepared or target paths occupied")
    journal = root / JOURNAL
    temp = Path(tempfile.mkdtemp(prefix=".migration-", dir=journal.parent))
    try:
        staged = temp / "prepared"
        manager.initialize(staged)
        original = temp / "original"
        adapted = temp / "adapted"
        original.mkdir()
        (adapted / "bin").mkdir(parents=True)
        for name in store.FILES:
            path = store.safe(root / "bin" / name)
            raw = path.read_bytes()
            config.atomic_write(original / name, raw, acl_source=path)
            (adapted / "bin" / name).write_bytes(adapt_legacy(name, raw))
        manager.stage(staged, LEGACY, adapted, release_format=1)
        shutil.rmtree(adapted)
        manager.stage(staged, version, source, release_format=release_format)
        # Start on the exact legacy bytes; activate the candidate separately.
        manager.activate(staged, LEGACY, 0)
        snapshot(db, temp / "tasks.before.sqlite3")
        quiet_database(db)
        if info["legacy_files"] != {name: store.hash_file(root / "bin" / name) for name in store.FILES}:
            raise store.StoreError("Legacy files changed during preparation")
        _, legacy = store.verify_release(staged, LEGACY)
        store.validate_hashes(original, store.FILES, info["legacy_files"])
        for name in store.FILES:
            raw = (original / name).read_bytes()
            if (staged / "releases" / LEGACY / "bin" / name).read_bytes() != adapt_legacy(name, raw):
                raise store.StoreError("Adapted legacy release differs")
        store.atomic_json(temp / "migration.json", {
            "format": 1, "candidate": version, "legacy": info["legacy_files"],
            "snapshot": store.hash_file(temp / "tasks.before.sqlite3"),
            "phase": "prepared",
        })
        os.rename(temp, journal)
    finally:
        if temp.exists():
            shutil.rmtree(temp)
    return {"prepared": True, "candidate": version, "initial_version": LEGACY}


@contextmanager
def journal_lock(root):
    journal = store.safe(root / JOURNAL)
    if not journal.is_dir():
        raise store.StoreError("Migration not prepared")
    with store.file_lock(journal / "migration.lock"):
        with store.file_lock(root / "install.lock"):
            yield journal

def load(root, journal):
    data = store.read_json(journal / "migration.json")
    if set(data) != {"format", "candidate", "legacy", "snapshot", "phase"} or data["format"] != 1:
        raise store.StoreError("Invalid migration journal")
    if data["phase"] not in ("prepared", "applying", "complete"):
        raise store.StoreError("Invalid migration phase")
    candidate = store.version_name(data["candidate"])
    if candidate == LEGACY:
        raise store.StoreError("Invalid candidate")
    staged = store.verify_root(journal / "prepared")
    _, legacy = store.verify_release(staged, LEGACY)
    store.verify_release(staged, candidate)
    original = store.safe(journal / "original")
    store.validate_hashes(original, store.FILES, data["legacy"])
    for name in store.FILES:
        raw = (original / name).read_bytes()
        if (staged / "releases" / LEGACY / "bin" / name).read_bytes() != adapt_legacy(name, raw):
            raise store.StoreError("Adapted legacy backup differs")
    if store.hash_file(journal / "tasks.before.sqlite3") != data["snapshot"]:
        raise store.StoreError("Database snapshot checksum mismatch")
    if store.pointer(staged) != {"generation": 1, "current": LEGACY, "previous": None}:
        raise store.StoreError("Unexpected prepared activation pointer")
    return data, staged


def items(staged, candidate):
    # Write dependencies before stable entry points. All paths are fixed or
    # validated version identifiers; there is no manifest-supplied path.
    paths = []
    for version in (LEGACY, candidate):
        prefix = "releases/" + version
        _, manifest = store.verify_release(staged, version)
        paths.extend(prefix + "/bin/" + name for name in store.release_inventory(manifest["format"]))
        paths.append(prefix + "/manifest.json")
    paths.extend(("current.json", store.MARKER, "bin/_agent_runtime.py"))
    paths.extend("bin/" + name for name in ENTRYPOINTS)
    return [(path, store.safe(staged / path)) for path in paths]


def preflight(root, data, staged):
    for relative, source in items(staged, data["candidate"]):
        target = store.safe(root / relative)
        expected = store.hash_file(source)
        if relative in ("bin/" + name for name in ENTRYPOINTS):
            name = target.name
            allowed = {expected, data["legacy"][name]}
        else:
            allowed = {None, expected}
        actual = store.hash_file(target) if target.exists() else None
        if actual not in allowed:
            raise store.StoreError("Migration target differs: " + relative)
    if store.hash_file(root / "bin/agent-toast.exe") != data["legacy"]["agent-toast.exe"]:
        raise store.StoreError("Legacy toast helper changed")
    releases = root / "releases"
    if releases.exists():
        if not releases.is_dir() or set(p.name for p in releases.iterdir()) - {LEGACY, data["candidate"]}:
            raise store.StoreError("Unexpected existing release directory")
        for version in (LEGACY, data["candidate"]):
            directory = store.safe(releases / version)
            if directory.exists():
                if set(p.name for p in directory.iterdir()) - {"bin", "manifest.json"}:
                    raise store.StoreError("Unexpected existing release entries")
                binary = store.safe(directory / "bin")
                _, manifest = store.verify_release(staged, version)
                if binary.exists() and set(p.name for p in binary.iterdir()) - set(store.release_inventory(manifest["format"])):
                    raise store.StoreError("Unexpected existing release files")


def apply(root, quiescent=False, keep_servers=False):
    if quiescent == keep_servers:
        raise store.StoreError("Select exactly one cutover mode")
    root, db = legacy_paths(root)
    with journal_lock(root) as journal:
        data, staged = load(root, journal)
        if data["phase"] == "complete":
            store.active_release(root)
            return {"adopted": False, "current": store.pointer(root)["current"]}
        quiet_database(db)
        preflight(root, data, staged)
        if keep_servers:
            # Only use the reviewed, transition-compatible bootstrap, never
            # a previously prepared incompatible dispatcher.
            for name in store.BOOTSTRAP:
                source = SOURCE / "scripts" / ("runtime_store.py" if name == "_agent_runtime.py" else "runtime_dispatch.py")
                if store.hash_file(staged / "bin" / name) != store.hash_file(source):
                    raise store.StoreError("Prepared bootstrap lacks verified transition support")
        data["phase"] = "applying"
        store.atomic_json(journal / "migration.json", data)
        # Every replacement is individually atomic; a crash may leave a mixed
        # bootstrap. Resume with apply while sessions remain closed.
        for relative, source in items(staged, data["candidate"]):
            target = store.safe(root / relative)
            expected = store.hash_file(source)
            if target.exists() and store.hash_file(target) == expected:
                continue
            if target.exists():
                if relative not in ("bin/" + name for name in ENTRYPOINTS) or store.hash_file(target) != data["legacy"][target.name]:
                    raise store.StoreError("Target changed during adoption")
            elif relative in ("bin/" + name for name in ENTRYPOINTS):
                raise store.StoreError("Legacy entry point disappeared")
            config.atomic_write(target, source.read_bytes())
        store.verify_root(root)
        store.verify_release(root, LEGACY)
        store.verify_release(root, data["candidate"])
        data["phase"] = "complete"
        store.atomic_json(journal / "migration.json", data)
        return {"adopted": True, "current": LEGACY, "candidate": data["candidate"]}


def recover(root, quiescent=False):
    """Restore the original direct entry points before completed adoption.

    Prepared files are retained intentionally so adoption can be resumed.
    After completion, use normal version rollback instead.
    """
    if not quiescent:
        raise store.StoreError("Explicit quiescent-session confirmation required")
    root, db = legacy_paths(root)
    with journal_lock(root) as journal:
        data, staged = load(root, journal)
        if data["phase"] == "complete":
            raise store.StoreError("Migration completed; use managed runtime rollback")
        quiet_database(db)
        preflight(root, data, staged)
        for name in ENTRYPOINTS:
            target = store.safe(root / "bin" / name)
            if store.hash_file(target) == data["legacy"][name]:
                continue
            source = store.safe(journal / "original" / name)
            config.atomic_write(target, source.read_bytes())
        data["phase"] = "prepared"
        store.atomic_json(journal / "migration.json", data)
        return {"legacy_entrypoints_restored": True, "prepared_files_retained": True}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True, type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("plan")
    prepare_parser = sub.add_parser("prepare")
    prepare_parser.add_argument("version")
    for name in ("apply", "recover"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--quiescent", action="store_true")
        if name == "apply":
            cmd.add_argument("--keep-servers", action="store_true")
    a = p.parse_args()
    try:
        if a.command == "plan":
            result = plan(a.root)
        elif a.command == "prepare":
            result = prepare(a.root, a.version)
        elif a.command == "apply":
            result = apply(a.root, a.quiescent, a.keep_servers)
        else:
            result = recover(a.root, a.quiescent)
        print(json.dumps(result))
        return 0 if a.command != "plan" or result["ready"] else 1
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, store.StoreError)
                          else type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
