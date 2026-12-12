"""Explicit, recoverable bootstrap inventory migration; no runtime activation.

The two-file transition is fail-closed, not atomic. Quiescence is an external
operator requirement because legacy launchers do not honor installer locks.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

import configure_native as config
import migrate_legacy as legacy
import runtime_store as store

SOURCE = Path(__file__).resolve().parent
OLD_HELPER = "de346e22ea1d74a2494a86b64c53918ccb8a1083f58a1d4dd49684053a52447f"
DISPATCH = "7b229b860a633615d5f40a2fc2713ae9fbdf3b667a77304e7e100b5403fe895a"
HELPER = "_agent_runtime.py"
FILES = ("old-helper.py", "new-helper.py", "old-marker.json", "new-marker.json")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path, limit=1024*1024):
    path = store.safe(path)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise store.StoreError("Expected regular non-hardlinked migration file")
    with path.open("rb") as stream:
        raw = stream.read(limit+1)
    if len(raw) > limit:
        raise store.StoreError("Oversized migration file")
    return raw


def marker_bytes(helper_hash):
    return (json.dumps({"format":1, "bootstrap":{
        **{name:DISPATCH for name in store.BOOTSTRAP[:2]},
        HELPER:helper_hash}}, indent=2, sort_keys=True)+"\n").encode("utf-8")


def marker_valid(raw, helper_hash):
    expected = json.loads(marker_bytes(helper_hash))
    actual = json.loads(raw, object_pairs_hook=store.unique_object)
    return isinstance(actual,dict) and type(actual.get("format")) is int and actual == expected


def paths(root, journal=None):
    root = store.safe(root)
    if ".." in root.parts or not root.is_dir():
        raise store.StoreError("Require canonical managed runtime root")
    for name in ("bin","releases","notification-state"):
        if not store.safe(root/name).is_dir():
            raise store.StoreError("Missing runtime directory")
    for name in store.BOOTSTRAP[:2]:
        if digest(read(root/"bin"/name)) != DISPATCH:
            raise store.StoreError("Unsupported stable dispatcher")
    if journal is None:
        return root
    journal = store.safe(journal)
    if (".." in journal.parts or journal == root or root in journal.parents
            or journal in root.parents or not journal.parent.is_dir()):
        raise store.StoreError("Require external migration journal")
    return root,journal


def current_generation(root, expected):
    pointer = store.pointer(root)
    if type(expected) is not int or expected < 1 or pointer["generation"] != expected:
        raise store.StoreError("Activation generation changed; inspect status")
    for version in (pointer["current"],pointer["previous"]):
        if version is not None:
            _, manifest = store.verify_release(root,version)
            if manifest["format"] != 1:
                raise store.StoreError("Bootstrap migration requires legacy active and rollback releases")
    return pointer


def quiet(root):
    db = store.safe(root/"notification-state/tasks.sqlite3")
    if db.exists():
        legacy.quiet_database(db)
    return db


def inputs(root, expected):
    root = paths(root)
    store.verify_root(root)
    pointer = current_generation(root, expected)
    old = read(root/"bin"/HELPER)
    marker = read(root/store.MARKER,65536)
    new = read(SOURCE/"runtime_store.py")
    if digest(old) != OLD_HELPER or not marker_valid(marker, OLD_HELPER):
        raise store.StoreError("Unsupported predecessor bootstrap")
    if digest(new) == OLD_HELPER:
        raise store.StoreError("Migration source has no new helper")
    return pointer, {
        "old-helper.py":old, "new-helper.py":new,
        "old-marker.json":marker, "new-marker.json":marker_bytes(digest(new))}


def plan(root, expected):
    root = paths(root)
    pointer, data = inputs(root, expected)
    quiet(root)
    return {"generation":pointer["generation"],"current":pointer["current"],
            "previous":pointer["previous"],"old_helper":OLD_HELPER,
            "new_helper":digest(data["new-helper.py"]),
            "requires_external_quiescence":True,"changed":False}


def prepare_locked(root, journal, expected):
    pointer, data = inputs(root,expected)
    db = quiet(root)
    if journal.exists():
        raise store.StoreError("Migration journal already exists; use recovery")
    temp = Path(tempfile.mkdtemp(prefix=".bootstrap-migration-",dir=journal.parent))
    try:
        for name,raw in data.items():
            config.atomic_write(temp/name,raw,acl_source=root/("bin/"+HELPER if name.endswith(".py") else store.MARKER))
        metadata = {"format":1,"root":str(root),"pointer":pointer,
                    "files":{name:digest(raw) for name,raw in data.items()},"database_backup":None}
        if db.exists():
            backup=temp/"tasks.before.sqlite3"
            legacy.snapshot(db,backup)
            metadata["database_backup"]=store.hash_file(backup)
        store.atomic_json(temp/"migration.json",metadata)
        # Revalidate inputs and quiet database before publishing the journal.
        if inputs(root,expected)!=(pointer,data):
            raise store.StoreError("Bootstrap changed during preparation")
        quiet(root)
        os.rename(temp,journal)
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def journal_data(root,journal,expected):
    meta=store.read_json(journal/"migration.json")
    if (set(meta)!={"format","root","pointer","files","database_backup"}
            or type(meta["format"]) is not int or meta["format"]!=1
            or Path(meta["root"])!=root or meta["pointer"]!=current_generation(root,expected)):
        raise store.StoreError("Invalid or stale bootstrap migration journal")
    data={name:read(journal/name,65536 if name.endswith(".json") else 1024*1024) for name in FILES}
    if meta["files"]!={name:digest(raw) for name,raw in data.items()}:
        raise store.StoreError("Migration journal checksum mismatch")
    if (digest(data["old-helper.py"])!=OLD_HELPER
            or data["new-helper.py"]!=read(SOURCE/"runtime_store.py")
            or not marker_valid(data["old-marker.json"],OLD_HELPER)
            or data["new-marker.json"]!=marker_bytes(digest(data["new-helper.py"]))):
        raise store.StoreError("Migration journal is not a supported transition")
    backup=meta["database_backup"]
    if backup is not None and (not isinstance(backup,str) or not store.HASH.fullmatch(backup)
            or store.hash_file(journal/"tasks.before.sqlite3")!=backup):
        raise store.StoreError("Migration database backup checksum mismatch")
    return data


def apply_locked(root,journal,expected,direction):
    data=journal_data(root,journal,expected)
    quiet(root)
    helper=root/"bin"/HELPER
    marker=root/store.MARKER
    # Recovery accepts only the two exact known byte sequences for each file.
    # An unexpected external edit is never overwritten.
    before_helper,before_marker=read(helper),read(marker,65536)
    if before_helper not in (data["old-helper.py"],data["new-helper.py"]) or before_marker not in (
            data["old-marker.json"],data["new-marker.json"]):
        raise store.StoreError("Unexpected bootstrap bytes; manual review required")
    if direction=="old":
        # A legacy helper cannot validate a format-2 retained payload. Runtime
        # rollback with the newer helper is preferred after staging such files.
        for entry in store.safe(root/"releases").iterdir():
            _,manifest=store.verify_release(root,entry.name)
            if manifest["format"]!=1:
                raise store.StoreError("Extended release retained; keep the compatible bootstrap")
    target_helper,target_marker=data[direction+"-helper.py"],data[direction+"-marker.json"]
    if read(helper)!=before_helper or read(marker,65536)!=before_marker:
        raise store.StoreError("Bootstrap changed during migration")
    if before_helper!=target_helper:
        config.atomic_write(helper,target_helper)
    if read(helper)!=target_helper or read(marker,65536)!=before_marker:
        raise store.StoreError("Marker changed during bootstrap migration")
    if before_marker!=target_marker:
        config.atomic_write(marker,target_marker)
    store.verify_root(root)
    pointer=current_generation(root,expected)
    if read(helper)!=target_helper or read(marker,65536)!=target_marker:
        raise store.StoreError("Bootstrap migration verification failed")
    return {"direction":direction,"generation":pointer["generation"],
            "current":pointer["current"],"bootstrap_verified":True,
            "runtime_activated":False,"journal":str(journal)}


def migrate(root,journal,expected,confirmed=False):
    if not confirmed:
        raise store.StoreError("Explicit external quiescence confirmation required")
    root,journal=paths(root,journal)
    with store.file_lock(root/"install.lock"):
        prepare_locked(root,journal,expected)
        return apply_locked(root,journal,expected,"new")


def recover(root,journal,expected,direction,confirmed=False):
    if not confirmed or direction not in ("old","new"):
        raise store.StoreError("Require explicit quiescence and recovery direction")
    root,journal=paths(root,journal)
    with store.file_lock(root/"install.lock"):
        return apply_locked(root,journal,expected,direction)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--expect-generation",type=int,required=True)
    parser.add_argument("--journal",type=Path)
    parser.add_argument("--confirm-quiescent",action="store_true")
    parser.add_argument("operation",choices=("plan","migrate","recover-new","recover-old"))
    a=parser.parse_args()
    try:
        if a.operation=="plan":
            result=plan(a.root,a.expect_generation)
        elif a.journal is None:
            raise store.StoreError("External journal path required")
        elif a.operation=="migrate":
            result=migrate(a.root,a.journal,a.expect_generation,a.confirm_quiescent)
        else:
            result=recover(a.root,a.journal,a.expect_generation,a.operation.split("-")[1],a.confirm_quiescent)
        print(json.dumps(result))
        return 0
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error) as exc:
        print(json.dumps({"error":str(exc) if isinstance(exc,store.StoreError) else type(exc).__name__}),file=sys.stderr)
        return 1


if __name__=="__main__":
    sys.exit(main())
