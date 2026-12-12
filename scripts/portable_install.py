"""Verify and install an extracted, trusted AgentNotifier distribution.

No hooks, registry registration, scheduler, PATH edits or downloads.
Verify the published archive digest before extraction or execution.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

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
BRIDGE_FILES = FILES + ("bin/agent_notify_acpx.mjs", "scripts/migrate_bootstrap.py")


def archive_inventory(format_number, version):
    if type(format_number) is not int:
        raise store.StoreError("Invalid distribution format")
    if format_number == 1 and version == "0.6.0-rc.1":
        return LEGACY_FILES
    if format_number == 2:
        return FILES
    if format_number == 3:
        return BRIDGE_FILES
    raise store.StoreError("Unsupported distribution format or version")


def verify_bundle(source: Path):
    source = store.safe(source)
    obj = store.read_json(source / MANIFEST)
    if (set(obj) != {"format", "version", "commit", "platform", "files"}
            or type(obj["format"]) is not int or obj["format"] not in (2,3)
            or obj["platform"] != "windows-x64"
            or not isinstance(obj["commit"], str)
            or not re.fullmatch(r"[0-9a-f]{40}", obj["commit"])):
        raise store.StoreError("Invalid distribution metadata")
    store.version_name(obj["version"])
    store.validate_hashes(source, archive_inventory(obj["format"], obj["version"]), obj["files"])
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
        names = archive_inventory(manifest["format"], manifest["version"])
        for name in names:
            target = snapshot / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(store.safe(source / name), target)
        store.validate_hashes(snapshot, names, manifest["files"])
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
            manager.stage(candidate, proposal["version"], snapshot, release_format=manifest["format"]-1)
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
        result = manager.stage(root, proposal["version"], snapshot, release_format=manifest["format"]-1)
        return {**result, "activated": False, "current": store.pointer(root)["current"]}


def _mentions_root(value, root):
    # Conservative reference detection, not ownership authorization. Match
    # canonical slash/case variants and JSON-escaped Windows path literals.
    if isinstance(value, str):
        slash=chr(92)
        normalized=value.replace(slash*2,slash).replace("/",slash).casefold()
        target=str(root).replace("/",slash).casefold()
        return target in normalized
    if isinstance(value, list):
        return any(_mentions_root(v, root) for v in value)
    if isinstance(value, dict):
        return any(_mentions_root(v, root) for v in value.values())
    return False


def _hook_inventory(home, root):
    import configure_native as hooks
    result={}
    for agent in sorted(hooks.INVENTORY):
        try:
            path=hooks.safe_path(home,hooks.relative(agent))
            raw=hooks.read(path)
            if raw is None:
                result[agent]="absent"
            else:
                value=raw.decode("utf-8-sig") if agent=="opencode" else hooks.decode(raw)
                result[agent]="possible_reference" if _mentions_root(value,root) else "no_literal_reference"
        except (OSError,ValueError,TypeError,RecursionError):
            result[agent]="unverifiable"
    return result


def _sender_inventory(root):
    import configure_toast_identity as identity
    try:
        values=identity.registry_values()
        if values is None:return "absent"
        if values==identity.expected_values(root):return "owned_registration"
        if identity.retired_fingerprint(values):return "retired_registration"
        marker=values.get("AgentNotifierRoot")
        if marker and isinstance(marker[0],str) and _mentions_root(marker[0],root):
            return "possible_reference"
        return "other_or_conflicting_registration"
    except (OSError,ValueError,TypeError,KeyError):
        return "unverifiable"


def _scheduler_inventory(root):
    # Exact known task name, current account's accessible Task Scheduler view.
    # A nonzero result is not proof of absence (access denial/localization).
    from plan_recovery_task import TASK_NAME,NS
    try:
        proc=subprocess.run([str(Path(os.environ["SystemRoot"])/"System32/schtasks.exe"),
                             "/Query","/TN",chr(92)+TASK_NAME,"/XML"],
                            stdin=subprocess.DEVNULL,capture_output=True,timeout=10,
                            creationflags=subprocess.CREATE_NO_WINDOW)
        if proc.returncode or len(proc.stdout)>1024*1024:
            return "absent_or_unverifiable"
        try:
            xml=ET.fromstring(proc.stdout)
        except ET.ParseError:
            # schtasks can declare UTF-16 while redirecting ASCII-compatible
            # bytes. Decode only unambiguous ASCII; never guess a codepage.
            if not proc.stdout.isascii():
                raise
            xml=ET.fromstring(proc.stdout.decode("ascii"))
        actions=xml.find("{"+NS+"}Actions")
        if actions is None:return "unverifiable"
        return ("possible_reference" if any(_mentions_root(v.text or "",root) for v in actions.iter())
                else "no_literal_reference")
    except (OSError,ValueError,KeyError,subprocess.SubprocessError,ET.ParseError):
        return "unverifiable"


def _state_inventory(root):
    path=store.safe(root/"notification-state/tasks.sqlite3")
    # Do not open a database with live/recovery sidecars. A quiescent DB is
    # still required for any later archival; this is not a process exclusion lock.
    if any(store.safe(path.with_name(path.name+suffix)).exists()
           for suffix in ("-wal","-shm","-journal")):
        return {"status":"sidecars_present"}
    if not path.exists():return {"status":"absent"}
    try:
        # WAL-mode databases can create shared-memory files even when
        # opened read-only. Refuse them rather than alter the inventory.
        with path.open("rb") as stream:
            header=stream.read(100)
        if len(header)<100 or header[:16]!=b"SQLite format 3"+bytes([0]):
            return {"status":"unverifiable"}
        if header[18:20]!=bytes([1,1]):
            return {"status":"unsupported_or_wal_journal_mode"}
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
                return {"status":"integrity_failed"}
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            counts={}
            for table,where,key in (
                ("tasks","ended IS NULL","open_tasks"),
                ("native_sessions","active<>0","active_native_sessions"),
                ("events","delivery='claimed'","claimed_task_events"),
                ("native_events","delivery='claimed'","claimed_native_events"),
                ("queued_requests","request_id IS NULL","unacknowledged_queue_records")):
                counts[key]=db.execute("SELECT count(*) FROM "+table+" WHERE "+where).fetchone()[0] if table in tables else None
            return {"status":"read_only_snapshot",**counts}
    except (OSError,sqlite3.Error):
        return {"status":"unverifiable"}


def decommission_plan(root, home=None):
    """Non-mutating inventory, never a declaration that removal is safe."""
    root=store.safe(root)
    home=store.safe(Path.home() if home is None else home)
    if ".." in root.parts or ".." in home.parts:
        raise store.StoreError("Noncanonical inventory path")
    for target_home in (home,store.safe(Path.home())):
        shared=target_home/".agents"
        if root==target_home or root in target_home.parents or root==shared or shared in root.parents:
            raise store.StoreError("Refuse shared or home installation root")
    root=store.verify_root(root)
    pointer=store.pointer(root)
    if pointer["current"] is None:
        raise store.StoreError("Require an activated portable installation")
    if store.safe(root/"notification-state/runtime-migration").exists():
        raise store.StoreError("Migrated legacy root is not a portable installation")
    # Format-2 portable installations retain the license inventory per version.
    # This is eligibility evidence, not proof of exclusive directory ownership.
    legal=store.safe(root/"legal"/pointer["current"])
    if not legal.is_dir() or {p.name for p in legal.iterdir()}!=set(LEGAL_FILES):
        raise store.StoreError("Missing portable legal inventory")
    for name in LEGAL_FILES:
        if not store.safe(legal/name).is_file():
            raise store.StoreError("Invalid portable legal inventory")
    runtime=manager.status(root)
    if not runtime["active_valid"]:
        raise store.StoreError("Active runtime is invalid")
    allowed={store.MARKER,"bin","releases","notification-state","legal","current.json","install.lock"}
    unexpected=sum(item.name not in allowed for item in root.iterdir())
    state=_state_inventory(root)
    hooks=_hook_inventory(home,root)
    sender=_sender_inventory(root)
    scheduler=_scheduler_inventory(root)
    configured=store.safe(root/"notification-state/toast-identity.json").exists()
    findings=[]
    if unexpected:findings.append("unexpected_root_entries")
    if any(v!="verified" for v in runtime["releases"].values()):findings.append("unverified_release")
    if state["status"] not in ("absent","read_only_snapshot"):findings.append("state_unverifiable_or_busy")
    if state["status"]=="read_only_snapshot" and any(v is None for v in state.values()):
        findings.append("partial_state_schema")
    if any(isinstance(v,int) and v>0 for v in state.values()):findings.append("unsettled_state")
    if any(v in ("possible_reference","unverifiable") for v in hooks.values()):findings.append("native_hook_review_required")
    if configured or sender!="absent":findings.append("sender_review_required")
    if scheduler!="no_literal_reference":findings.append("scheduler_review_required")
    return {"mode":"decommission_plan","root":str(root),"runtime":runtime,
            "state":state,"known_native_configs":hooks,"sender":sender,
            "sender_config_present":configured,"known_recovery_task":scheduler,
            "unexpected_root_entries":unexpected,"findings":findings,
            "removal_authorized":False,"changed":False,
            "manual_gates":["stop_new_submissions","verify_all_pinned_processes_and_external_references",
                            "rollback_owned_hook_transactions","disable_owned_sender_and_scheduler_if_applicable",
                            "verify_quiescent_state_and_backup","separate_authorization_for_archival"]}


ARCHIVE_SUFFIX = ".agent-notifier-archived"


def _archive_paths(root):
    if os.name!="nt":
        raise store.StoreError("Archive and restore require Windows no-overwrite rename semantics")
    root=store.safe(root)
    home=store.safe(Path.home())
    shared=home/".agents"
    if (".." in root.parts or root==home or root in home.parents
            or root==shared or shared in root.parents
            or not root.name or root.name.casefold().endswith(ARCHIVE_SUFFIX)):
        raise store.StoreError("Require a dedicated original portable root")
    if not root.parent.is_dir():
        raise store.StoreError("Installation parent must exist")
    return root,store.safe(root.with_name(root.name+ARCHIVE_SUFFIX))


def _archive_fingerprint(root):
    """Strict portable layout, checked contents, bounded deterministic digest."""
    root=store.verify_root(root)
    pointer=store.pointer(root)
    if pointer["current"] is None:
        raise store.StoreError("Require an activated portable installation")
    dirs={"bin","releases","notification-state","legal"}
    files={store.MARKER,"current.json","install.lock"}
    files.update("bin/"+name for name in store.BOOTSTRAP)
    # Only known state is eligible. Backups, custom files, WAL sidecars and
    # migrated roots need manual review rather than automatic movement.
    state=store.safe(root/"notification-state")
    if store.safe(state/"tasks.sqlite3").exists():
        files.add("notification-state/tasks.sqlite3")
    releases=store.safe(root/"releases")
    versions=set()
    for entry in releases.iterdir():
        name=store.version_name(entry.name)
        _, manifest=store.verify_release(root,name)
        versions.add(name)
        dirs.update({"releases/"+name,"releases/"+name+"/bin","legal/"+name})
        files.add("releases/"+name+"/manifest.json")
        files.update("releases/"+name+"/bin/"+n for n in store.release_inventory(manifest["format"]))
        files.update("legal/"+name+"/"+n for n in LEGAL_FILES)
    if pointer["current"] not in versions or (pointer["previous"] is not None and pointer["previous"] not in versions):
        raise store.StoreError("Activation pointer references absent release")
    # Explicit inventory, no recursive traversal into unknown or reparse entries.
    digest=hashlib.sha256()
    for folder in sorted({"",*dirs}):
        directory=store.safe(root/folder)
        if not directory.is_dir():
            raise store.StoreError("Missing portable directory")
        prefix=folder+"/" if folder else ""
        expected={n[len(prefix):] for n in files|dirs
                  if n.startswith(prefix) and "/" not in n[len(prefix):]}
        if {entry.name for entry in directory.iterdir()}!=expected:
            raise store.StoreError("Unexpected or missing archive inventory entries")
        digest.update(("D:"+folder+chr(0)).encode("utf-8"))
    for name in sorted(files):
        path=store.safe(root/name)
        if not path.is_file():
            raise store.StoreError("Nonregular archive inventory entry")
        # Refuse hardlinked files: a separate external owner may exist.
        if path.stat().st_nlink!=1:
            raise store.StoreError("Hardlinked archive inventory entry")
        digest.update(("F:"+name+chr(0)+store.hash_file(path)+chr(0)).encode("utf-8"))
    return digest.hexdigest()


def _verify_retired_sender_receipt(root, receipt_path):
    import configure_toast_identity as identity
    from plan_recovery_task import _receipt_path
    path = _receipt_path(root, receipt_path)
    expected = identity._retirement_receipt(root)
    if store.read_json(path) != expected:
        raise store.StoreError("Invalid or foreign sender retirement receipt")
    if identity.registry_values() != identity.retired_values(expected["fingerprint"]):
        raise store.StoreError("Retired sender registration does not match receipt")
    return expected["fingerprint"]


def archive_plan(root, sender_receipt=None):
    root,archive=_archive_paths(root)
    if archive.exists():
        raise store.StoreError("Archive destination already exists")
    report=decommission_plan(root)
    blockers=list(report["findings"])
    manual_reviews=["verify_all_pinned_processes_and_external_references",
                    "stop_new_launches_and_verify_backup"]
    # A potentially unrelated sender or inaccessible/absent named task is not
    # proof of detachment. Keep explicit operator review as a separate gate.
    if report["sender"]=="other_or_conflicting_registration" and not report["sender_config_present"]:
        blockers=[v for v in blockers if v!="sender_review_required"]
        manual_reviews.append("verify_other_or_conflicting_sender_is_unrelated")
    sender_fingerprint = None
    if report["sender"]=="retired_registration" and not report["sender_config_present"]:
        sender_fingerprint = _verify_retired_sender_receipt(root, sender_receipt)
        blockers=[v for v in blockers if v!="sender_review_required"]
        manual_reviews.append("verify_retired_sender_external_references")
    elif sender_receipt is not None:
        raise store.StoreError("Sender receipt supplied but matching retired sender is absent or configured")
    if report["known_recovery_task"]=="absent_or_unverifiable":
        blockers=[v for v in blockers if v!="scheduler_review_required"]
        manual_reviews.append("verify_named_scheduler_task_absent_or_unrelated")
    if blockers:
        raise store.StoreError("Archive blocked: "+", ".join(blockers))
    fingerprint=_archive_fingerprint(root)
    if store.pointer(root)["generation"]!=report["runtime"]["generation"]:
        raise store.StoreError("Generation changed during archive inspection")
    return {"mode":"archive_plan","root":str(root),"archive":str(archive),
            "generation":report["runtime"]["generation"],"fingerprint":fingerprint,
            "manual_review_required":True,"manual_reviews":manual_reviews,
            "sender":report["sender"],"sender_fingerprint":sender_fingerprint,
            "known_recovery_task":report["known_recovery_task"],"changed":False}


def _require_archive_confirmation(generation,fingerprint,confirmed):
    if (type(generation) is not int or generation<1
            or not isinstance(fingerprint,str) or not store.HASH.fullmatch(fingerprint)
            or not confirmed):
        raise store.StoreError("Require reviewed generation, fingerprint and explicit confirmation")


def archive_installation(root,generation,fingerprint,confirmed=False,sender_receipt=None):
    """Rename a fully reviewed, quiescent portable root; never delete."""
    _require_archive_confirmation(generation,fingerprint,confirmed)
    root,archive=_archive_paths(root)
    plan=archive_plan(root,sender_receipt)
    if plan["generation"]!=generation or plan["fingerprint"]!=fingerprint:
        raise store.StoreError("Archive plan changed; inspect again")
    # Existing launchers do not honor a global quiescence lock. The operator
    # must stop new launches and verify all pinned processes and references.
    # On Windows rename fails rather than overwriting any existing target.
    # Never copy/delete, retry a failed rename, or hold install.lock open.
    os.rename(root,archive)
    return {"mode":"archived","root":str(root),"archive":str(archive),
            "generation":generation,"fingerprint":fingerprint,"history_retained":True}


def restore_installation(root,generation,fingerprint,confirmed=False):
    """Restore the exact archived tree to its original absent sibling path."""
    _require_archive_confirmation(generation,fingerprint,confirmed)
    root,archive=_archive_paths(root)
    if root.exists():
        raise store.StoreError("Original installation path already exists")
    if not archive.is_dir():
        raise store.StoreError("Archived installation not found")
    # No external configuration is enabled or restored here.
    if store.pointer(store.verify_root(archive))["generation"]!=generation:
        raise store.StoreError("Archived generation changed")
    if _archive_fingerprint(archive)!=fingerprint:
        raise store.StoreError("Archived contents changed; inspect manually")
    os.rename(archive,root)
    return {"mode":"restored","root":str(root),"generation":generation,
            "fingerprint":fingerprint,"history_retained":True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--home", type=Path, default=Path.home(), help="Target home for decommission-plan")
    parser.add_argument("--expect-generation",type=int)
    parser.add_argument("--expect-fingerprint")
    parser.add_argument("--sender-receipt", type=Path,
                        help="External retirement receipt for archive-plan and archive")
    parser.add_argument("--confirm-quiescent",action="store_true",
                        help="Confirm external reference/process review, stopped launches and backup")
    parser.add_argument("operation", choices=("plan", "install", "stage", "decommission-plan",
                                             "archive-plan","archive","restore"))
    a = parser.parse_args()
    try:
        if a.sender_receipt is not None and a.operation not in ("archive-plan","archive"):
            raise store.StoreError("Sender receipt is only supported for archive-plan and archive")
        if a.operation=="decommission-plan":
            result=decommission_plan(a.root,a.home)
        elif a.operation=="archive-plan":
            result=archive_plan(a.root,a.sender_receipt)
        elif a.operation=="archive":
            result=archive_installation(a.root,a.expect_generation,a.expect_fingerprint,
                                        a.confirm_quiescent,a.sender_receipt)
        elif a.operation=="restore":
            result=restore_installation(a.root,a.expect_generation,a.expect_fingerprint,a.confirm_quiescent)
        else:
            result={"plan":plan,"install":install,"stage":stage}[a.operation](a.root)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, store.StoreError)
                          else type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
