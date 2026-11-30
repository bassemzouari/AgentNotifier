"""Plan, install, or roll back native hook configuration. Never installs runtime code."""
from __future__ import annotations

import argparse
import ctypes as C
from ctypes import wintypes as W
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = json.loads((ROOT / "adapters/hooks.json").read_text(encoding="utf-8"))
BACKUPS = ".agent-notifier-config-backups"
MAX_CONFIG = 4 * 1024 * 1024


class Conflict(ValueError):
    """An existing configuration cannot safely be changed."""


def checksum(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def safe_path(home: Path, relative: str) -> Path:
    """Reject symlinks and Windows reparse points on the configuration path."""
    rel = Path(relative)
    if rel.is_absolute() or rel.drive or ".." in rel.parts:
        raise Conflict("Unsafe relative path")
    current = home
    for part in (None, *rel.parts):
        if part is not None:
            current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise Conflict("Symlink or reparse point in configuration path")
    return current


def read(path: Path) -> bytes | None:
    try:
        if not path.is_file() and path.exists():
            raise Conflict("Expected regular configuration file")
        with path.open("rb") as stream:
            data = stream.read(MAX_CONFIG + 1)
    except FileNotFoundError:
        return None
    if len(data) > MAX_CONFIG:
        raise Conflict("Configuration exceeds size limit")
    return data


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Conflict("Duplicate JSON property; refusing to rewrite configuration")
        result[key] = value
    return result


def reject_constant(_value):
    raise Conflict("Nonstandard JSON number")


def decode(data: bytes | None) -> dict:
    obj = {} if data is None else json.loads(data.decode("utf-8-sig"),
                                            object_pairs_hook=unique_object,
                                            parse_constant=reject_constant)
    if not isinstance(obj, dict):
        raise Conflict("Expected JSON object")
    return obj


def relative(agent: str) -> str:
    return INVENTORY[agent]["config"].removeprefix("~/")


def hook_args(runtime: Path, agent: str, event: str) -> list[str]:
    return [str(runtime / "bin/agent_notify_native.py"), "hook", agent, event]


def desired(agent: str, before: bytes | None, runtime: Path, python: str) -> bytes:
    if agent == "opencode":
        template = (ROOT / INVENTORY[agent]["template"]).read_text(encoding="utf-8")
        output = template.replace("__PYTHON_JSON__", json.dumps(python)).replace(
            "__HANDLER_JSON__", json.dumps(str(runtime / "bin/agent_notify_native.py")))
        result = output.encode("utf-8")
        if before is not None:
            if before.replace(b"\r\n", b"\n") != result:
                raise Conflict("Existing dedicated OpenCode plugin differs; migrate explicitly")
            return before
        return result

    data = decode(before)
    if agent == "copilot":
        target = {"version": 1, "hooks": {
            event: [{"type": "command", "exec": python,
                     "args": hook_args(runtime, agent, event), "timeoutSec": 10}]
            for event in INVENTORY[agent]["events"]}}
        if before is not None:
            if data != target:
                raise Conflict("Existing dedicated Copilot hook file differs")
            return before
        return json_bytes(target)

    if agent == "antigravity":
        group = "local-agent-notifications"
        target = {"Stop": [{"type": "command", "command": subprocess.list2cmdline(
            [python, *hook_args(runtime, agent, "Stop")]), "timeout": 10}]}
        if group in data:
            if data[group] != target:
                raise Conflict("Existing Antigravity notification group differs")
            return before
        data[group] = target
        return json_bytes(data)

    if data.get("disableAllHooks") is True:
        raise Conflict("Hooks disabled by existing configuration")
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise Conflict("Unexpected hooks structure")
    changed = False
    for event in INVENTORY[agent]["events"]:
        args = hook_args(runtime, agent, event)
        if agent == "codex":
            handler = {"type": "command", "command": subprocess.list2cmdline([python, *args]),
                       "timeout": 3 if event == "Interrupt" else 10}
        else:
            handler = {"type": "command", "command": python, "args": args,
                       "timeout": 10, "onFailure": "continue"}
        expected = {"hooks": [handler]}
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise Conflict("Unexpected hook entries")
        owned = [entry for entry in entries if "agent_notify_native.py" in json.dumps(entry)]
        if owned:
            if owned != [expected]:
                raise Conflict("Existing AgentNotifier hook differs; migrate explicitly")
            continue
        entries.append(expected)
        changed = True
    return json_bytes(data) if changed or before is None else before


@dataclass(frozen=True)
class Change:
    agent: str
    before: bytes | None
    after: bytes

    def summary(self):
        return {"agent": self.agent, "path": relative(self.agent),
                "action": "unchanged" if self.before == self.after else
                          "create" if self.before is None else "update"}


def plan(home: Path, runtime: Path, agents: list[str], python: str) -> list[Change]:
    safe_path(home, ".")
    if not home.is_dir() or not runtime.is_dir():
        raise Conflict("Home and runtime must already exist")
    if (runtime / "agent-notifier-install.json").exists():
        from runtime_store import active_release
        active_release(runtime)
        required = ("agent-notify.py", "agent_notify_native.py")
    else:
        required = ("agent-notify.py", "agent_notify_native.py", "agent-toast.exe")
    for name in required:
        if not (runtime / "bin" / name).is_file():
            raise Conflict("Runtime incomplete; build or stage it first")
    return [Change(agent, before, desired(agent, before, runtime, python))
            for agent in dict.fromkeys(agents)
            for before in [read(safe_path(home, relative(agent)))]]


def protect_copy(source: Path, target: Path):
    """Apply the source DACL to an empty staging file without broader inheritance."""
    adv = C.WinDLL("advapi32", use_last_error=True)
    kernel = C.WinDLL("kernel32", use_last_error=True)
    get = adv.GetNamedSecurityInfoW
    get.argtypes = [W.LPWSTR, W.DWORD, W.DWORD, C.c_void_p, C.c_void_p,
                    C.POINTER(C.c_void_p), C.c_void_p, C.POINTER(C.c_void_p)]
    get.restype = W.DWORD
    set_info = adv.SetNamedSecurityInfoW
    set_info.argtypes = [W.LPWSTR, W.DWORD, W.DWORD, C.c_void_p, C.c_void_p,
                         C.c_void_p, C.c_void_p]
    set_info.restype = W.DWORD
    free = kernel.LocalFree
    free.argtypes = [C.c_void_p]
    free.restype = C.c_void_p
    acl, descriptor = C.c_void_p(), C.c_void_p()
    code = get(str(source), 1, 4, None, None, C.byref(acl), None, C.byref(descriptor))
    try:
        if code:
            raise C.WinError(code)
        if not acl:
            raise Conflict("Null source DACL; refusing to copy configuration")
        code = set_info(str(target), 1, 0x80000004, None, None, acl, None)
        if code:
            raise C.WinError(code)
    finally:
        if descriptor:
            free(descriptor)


def replace_existing(path: Path, temp: Path):
    # ReplaceFileW preserves the existing file's DACL and other attributes.
    # Never request flags that ignore ACL-merge failures.
    replace_file = C.WinDLL("kernel32", use_last_error=True).ReplaceFileW
    replace_file.argtypes = [W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                             C.c_void_p, C.c_void_p]
    replace_file.restype = W.BOOL
    if not replace_file(str(path), str(temp), None, 0, None, None):
        raise C.WinError(C.get_last_error())


def atomic_write(path: Path, content: bytes, *, acl_source: Path | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    existed = path.exists()
    try:
        # Close the empty file before setting its DACL. No configuration bytes
        # are written until the staging file is protected.
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".agent-notifier-")
        temp = Path(name)
        os.close(fd)
        source = acl_source or (path if existed else None)
        if source is not None:
            protect_copy(source, temp)
        with temp.open("wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if existed:
            replace_existing(path, temp)
        else:
            # Windows rename fails if a competing writer created the target.
            os.rename(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


@contextmanager
def locked(home: Path):
    """Serialize our installers; external applications do not honor this lock."""
    import msvcrt
    directory = safe_path(home, BACKUPS)
    directory.mkdir(exist_ok=True)
    lock = safe_path(home, BACKUPS + "/install.lock")
    with lock.open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield directory
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def restore(home: Path, transaction: Path):
    manifest_path = safe_path(home, str((transaction / "manifest.json").relative_to(home)))
    manifest = decode(read(manifest_path))
    if manifest.get("version") != 1 or not isinstance(manifest.get("changes"), list):
        raise Conflict("Invalid rollback manifest")
    actions = []
    seen = set()
    for entry in manifest["changes"]:
        if not isinstance(entry, dict) or set(entry) != {"agent", "before", "after"}:
            raise Conflict("Invalid rollback entry")
        if not isinstance(entry["after"], str) or not re.fullmatch("[a-f0-9]{64}", entry["after"]):
            raise Conflict("Invalid installed checksum")
        if entry["before"] is not None and (not isinstance(entry["before"], str)
                                            or not re.fullmatch("[a-f0-9]{64}", entry["before"])):
            raise Conflict("Invalid original checksum")
        agent = entry["agent"]
        if not isinstance(agent, str) or agent not in INVENTORY or agent in seen:
            raise Conflict("Invalid rollback agent")
        seen.add(agent)
        path = safe_path(home, relative(agent))
        before = (None if entry["before"] is None else
                  read(safe_path(home, str((transaction / (agent + ".before")).relative_to(home)))))
        if checksum(before) != entry["before"]:
            raise Conflict("Backup checksum mismatch")
        current = checksum(read(path))
        if current not in (entry["before"], entry["after"]):
            raise Conflict(f"{agent}: configuration changed since installation; refusing rollback")
        actions.append((path, before, current, entry["after"]))
    for path, before, current, after in reversed(actions):
        if current != after:
            continue
        if checksum(read(path)) != after:
            raise Conflict("Configuration changed during rollback")
        if before is None:
            path.unlink()
        else:
            atomic_write(path, before)


def apply(home: Path, runtime: Path, agents: list[str], python: str):
    with locked(home) as directory:
        changes = [c for c in plan(home, runtime, agents, python) if c.before != c.after]
        if not changes:
            return {"transaction": None, "changes": []}
        identifier = uuid.uuid4().hex
        transaction = directory / identifier
        transaction.mkdir()
        manifest = {"version": 1, "changes": [
            {"agent": c.agent, "before": checksum(c.before), "after": checksum(c.after)}
            for c in changes]}
        # Persist complete recovery information before replacing any target.
        for c in changes:
            if c.before is not None:
                source = safe_path(home, relative(c.agent))
                if read(source) != c.before:
                    raise Conflict("Configuration changed before backup")
                atomic_write(transaction / (c.agent + ".before"), c.before, acl_source=source)
        atomic_write(transaction / "manifest.json", json_bytes(manifest))
        try:
            for c in changes:
                path = safe_path(home, relative(c.agent))
                if read(path) != c.before:
                    raise Conflict("Configuration changed during installation")
                atomic_write(path, c.after)
        except Exception:
            try:
                restore(home, transaction)
            except Exception as rollback_error:
                raise Conflict(f"Partial installation; inspect transaction {identifier}; "
                               "automatic rollback refused or failed") from rollback_error
            raise
        return {"transaction": identifier, "changes": [c.summary() for c in changes]}


def rollback(home: Path, identifier: str):
    if not re.fullmatch("[a-f0-9]{32}", identifier):
        raise Conflict("Invalid transaction identifier")
    with locked(home) as directory:
        transaction = safe_path(home, f"{BACKUPS}/{identifier}")
        if not transaction.is_dir():
            raise Conflict("Unknown transaction")
        restore(home, transaction)
    return {"rolled_back": identifier}


def _same_json(a,b):
    # Unlike Python equality, distinguish booleans from numbers.
    return json.dumps(a,sort_keys=True,ensure_ascii=False)==json.dumps(b,sort_keys=True,ensure_ascii=False)


def _recorded_install(home,identifier,agent,runtime,python):
    if not isinstance(identifier,str) or not re.fullmatch("[a-f0-9]{32}",identifier):
        raise Conflict("Invalid transaction identifier")
    if agent not in ("claude","codex","antigravity"):
        raise Conflict("Selective detachment supports shared JSON hooks only; use exact rollback for dedicated files")
    manifest=decode(read(safe_path(home,f"{BACKUPS}/{identifier}/manifest.json")))
    if manifest.get("version")!=1 or not isinstance(manifest.get("changes"),list):
        raise Conflict("Invalid installation manifest")
    entries=manifest["changes"]
    seen=set()
    for entry in entries:
        if (not isinstance(entry,dict) or set(entry)!={"agent","before","after"}
                or not isinstance(entry["agent"],str) or entry["agent"] not in INVENTORY
                or entry["agent"] in seen):
            raise Conflict("Invalid installation entry")
        seen.add(entry["agent"])
        for name in ("before","after"):
            value=entry[name]
            if name=="before" and value is None:continue
            if not isinstance(value,str) or not re.fullmatch("[a-f0-9]{64}",value):
                raise Conflict("Invalid recorded checksum")
    matches=[e for e in entries if e["agent"]==agent]
    if len(matches)!=1:
        raise Conflict("Transaction did not install the selected adapter")
    entry=matches[0]
    before=None if entry["before"] is None else read(safe_path(home,f"{BACKUPS}/{identifier}/{agent}.before"))
    if checksum(before)!=entry["before"]:
        raise Conflict("Backup checksum mismatch")
    installed=desired(agent,before,runtime,python)
    if checksum(installed)!=entry["after"] or checksum(before)==entry["after"]:
        raise Conflict("Cannot reproduce recorded installation with this runtime and interpreter")
    return before,installed


def _detachment_change(home,identifier,agent,runtime,python):
    before,installed=_recorded_install(home,identifier,agent,runtime,python)
    path=safe_path(home,relative(agent))
    current=read(path)
    if current is None:
        raise Conflict("Selected configuration absent; inspect existing detachment")
    original,added,live=decode(before),decode(installed),decode(current)
    if agent=="antigravity":
        group="local-agent-notifications"
        if group in original or group not in added or group not in live or not _same_json(live[group],added[group]):
            raise Conflict("Owned notification group is missing, changed, or ambiguous")
        del live[group]
    else:
        original_hooks=original.get("hooks",{})
        installed_hooks=added.get("hooks",{})
        live_hooks=live.get("hooks")
        if not isinstance(live_hooks,dict):
            raise Conflict("Current hooks structure changed")
        removed=0
        for event in INVENTORY[agent]["events"]:
            old_entries=original_hooks.get(event,[])
            new_entries=installed_hooks.get(event,[])
            # The original installer only appends one complete hook group.
            if _same_json(old_entries,new_entries):
                continue
            if len(new_entries)!=len(old_entries)+1 or not _same_json(new_entries[:-1],old_entries):
                raise Conflict("Installation delta is not an appended hook group")
            expected=new_entries[-1]
            entries=live_hooks.get(event)
            if not isinstance(entries,list):
                raise Conflict("Owned hook event is missing or changed")
            indexes=[i for i,v in enumerate(entries) if _same_json(v,expected)]
            if len(indexes)!=1:
                raise Conflict("Owned hook group is missing, changed, or ambiguous")
            del entries[indexes[0]]
            removed+=1
            if not entries and event not in original_hooks:
                del live_hooks[event]
        if not removed:
            raise Conflict("No transaction-owned hook groups to detach")
        if not live_hooks and "hooks" not in original:
            del live["hooks"]
    # Refuse remaining references to this exact handler in the current
    # document (including a copied/modified hook). Do not erase them.
    # Check strings rather than serialized JSON to avoid escaped paths.
    handler=str(runtime/"bin/agent_notify_native.py").replace("/",chr(92)).casefold()
    def references(value):
        if isinstance(value,str):
            return handler in value.replace("/",chr(92)).casefold()
        if isinstance(value,list):return any(references(v) for v in value)
        if isinstance(value,dict):return any(references(v) for v in value.values())
        return False
    # A preexisting exact handler was not owned by the selected transaction.
    # Leave it intact and refuse to represent this as complete detachment.
    if references(live):
        raise Conflict("Additional handler references remain; inspect manually")
    output=before if before is not None and current==installed else json_bytes(live)
    return Change(agent,current,output)


def detach_plan(home,identifier,agent,runtime,python):
    change=_detachment_change(home,identifier,agent,runtime,python)
    return {"mode":"detach_plan","agent":agent,"installation_transaction":identifier,
            "expected_current_sha256":checksum(change.before),"result_sha256":checksum(change.after),
            "changed":False}


def detach(home,identifier,agent,runtime,python,expected_current_sha256):
    if not isinstance(expected_current_sha256,str) or not re.fullmatch("[a-f0-9]{64}",expected_current_sha256):
        raise Conflict("Require reviewed current configuration checksum")
    with locked(home) as directory:
        change=_detachment_change(home,identifier,agent,runtime,python)
        if checksum(change.before)!=expected_current_sha256:
            raise Conflict("Detachment plan changed; inspect again")
        target=safe_path(home,relative(agent))
        if read(target)!=change.before:
            raise Conflict("Configuration changed before detachment backup")
        receipt=uuid.uuid4().hex
        transaction=directory/receipt
        transaction.mkdir()
        # A normal v1 rollback transaction: its before image is the live
        # pre-detachment file, not the old installation backup.
        atomic_write(transaction/(agent+".before"),change.before,acl_source=target)
        manifest={"version":1,"changes":[{"agent":agent,"before":checksum(change.before),
                                           "after":checksum(change.after)}]}
        atomic_write(transaction/"manifest.json",json_bytes(manifest))
        if read(target)!=change.before:
            raise Conflict("Configuration changed during detachment; no replacement")
        try:
            atomic_write(target,change.after)
            if read(target)!=change.after:
                raise Conflict("Detachment replacement not verified")
        except (OSError,ValueError) as exc:
            raise Conflict("Detachment incomplete; inspect rollback transaction "+receipt) from exc
        return {"mode":"detached","agent":agent,"transaction":receipt,
                "installation_transaction":identifier,"result_sha256":checksum(change.after)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("plan", "apply", "rollback", "detach-plan", "detach"))
    p.add_argument("--home", type=Path, required=True, help="Explicit target home directory")
    p.add_argument("--runtime", type=Path, default=ROOT)
    p.add_argument("--agent", choices=sorted(INVENTORY), action="append")
    p.add_argument("--transaction")
    p.add_argument("--expect-current-sha256")
    a = p.parse_args()
    try:
        # absolute() rather than resolve(): retain detectable symlinks at the home root.
        home, runtime = a.home.absolute(), a.runtime.resolve()
        if a.command == "rollback":
            if not a.transaction:
                p.error("rollback requires --transaction")
            result = rollback(home, a.transaction)
        elif a.command in ("detach-plan","detach"):
            if not a.transaction or not a.agent or len(a.agent)!=1:
                p.error("detachment requires an installation --transaction and exactly one --agent")
            args=(home,a.transaction,a.agent[0],runtime,sys.executable)
            result=detach_plan(*args) if a.command=="detach-plan" else detach(*args,a.expect_current_sha256)
        else:
            if not a.agent:
                p.error("select one or more agents with --agent")
            if a.command == "plan":
                result = {"changes": [c.summary() for c in plan(home, runtime, a.agent, sys.executable)]}
            else:
                result = apply(home, runtime, a.agent, sys.executable)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Only own conflict text; avoid leaking vendor configuration or credentials.
        print(json.dumps({"error": str(exc) if isinstance(exc, Conflict) else type(exc).__name__}),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
