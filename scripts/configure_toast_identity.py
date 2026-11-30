"""Plan or explicitly enable/disable the dedicated per-user toast sender.

Disable switches future notifications back to the legacy sender. It does not
delete notification history or reset Windows notification preferences.
"""
import argparse
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import winreg

import runtime_store as store

IDENTITY = "AgentNotifier.Desktop"
KEY = r"Software\Classes\AppUserModelId"
CONFIG = {"identity": IDENTITY}


def config_path(root):
    return store.safe(root / "notification-state/toast-identity.json")


def expected_values(root):
    return {
        "DisplayName": ("AgentNotifier", winreg.REG_SZ),
        "ShowInSettings": (1, winreg.REG_DWORD),
        "AgentNotifierRoot": (str(root), winreg.REG_SZ),
    }


def _values_from_key(key):
    count = winreg.QueryInfoKey(key)
    if count[0]:
        raise store.StoreError("Sender registration contains unexpected subkeys")
    return {name: (value, kind) for name, value, kind in
            (winreg.EnumValue(key, i) for i in range(count[1]))}


def registry_values():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY + chr(92) + IDENTITY) as key:
            return _values_from_key(key)
    except FileNotFoundError:
        return None


def register_new(root):
    """Create only. RegCreateKeyEx disposition protects an existing key."""
    advapi = C.WinDLL("advapi32", use_last_error=True)
    create = advapi.RegCreateKeyExW
    create.argtypes = [W.HKEY, W.LPCWSTR, W.DWORD, W.LPWSTR, W.DWORD, W.DWORD,
                       C.c_void_p, C.POINTER(W.HKEY), C.POINTER(W.DWORD)]
    create.restype = W.LONG
    close = advapi.RegCloseKey
    close.argtypes = [W.HKEY]
    close.restype = W.LONG
    handle, disposition = W.HKEY(), W.DWORD()
    # HKEY_CURRENT_USER is a sign-extended predefined handle on 64-bit Windows.
    hive = W.HKEY(C.c_ssize_t(C.c_int(winreg.HKEY_CURRENT_USER).value).value)
    status = create(hive, KEY + "\\" + IDENTITY, 0, None, 0,
                    winreg.KEY_SET_VALUE, None, C.byref(handle), C.byref(disposition))
    if status:
        raise C.WinError(status)
    try:
        if disposition.value != 1:
            raise store.StoreError("Identity appeared concurrently; no values changed")
        # Write the ownership marker first. A partial registration is never
        # automatically adopted; a later plan will report the conflict.
        values = expected_values(root)
        for name in ("AgentNotifierRoot", "DisplayName", "ShowInSettings"):
            value, kind = values[name]
            winreg.SetValueEx(handle.value, name, 0, kind, value)
    finally:
        close(handle)


def inspect(root):
    release = store.active_release(root)
    path = config_path(root)
    configured = path.exists()
    if configured and store.read_json(path) != CONFIG:
        raise store.StoreError("Existing identity configuration is not managed by this installer")
    values = registry_values()
    owned = values is not None and values == expected_values(root)
    if values is not None and not owned:
        raise store.StoreError("Existing sender registration conflicts; no overwrite")
    # Do not switch to the dedicated sender if the active helper lacks support.
    probe = subprocess.run([str(release / "bin/agent-toast.exe"), "--preview", "AgentNotifier", "Identity check"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    if probe.returncode or 'activationType="protocol"' not in probe.stdout:
        raise store.StoreError("Active helper lacks dedicated identity support")
    return {"identity": IDENTITY, "configured": configured, "registered": owned,
            "ready": not configured or owned, "registry_scope": "HKCU", "root": str(root)}


def write_config(root):
    path = config_path(root)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".identity-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write((json.dumps(CONFIG) + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        # On Windows rename fails if destination exists. No overwrite.
        os.rename(temp, path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()


def configure(root, operation):
    root = store.verify_root(root)
    if operation == "plan":
        return {"mode": "plan", **inspect(root)}
    with store.file_lock(root / "install.lock"):
        if operation == "disable":
            # Allow disabling even after a rollback or a missing registry key.
            path = config_path(root)
            if path.exists():
                if store.read_json(path) != CONFIG:
                    raise store.StoreError("Unrecognized configuration; no removal")
                path.unlink()
            return {"mode": "disable", "configured": False, "history_retained": True}
        if operation != "enable":
            raise ValueError("Unknown operation")
        before = inspect(root)
        if not before["registered"]:
            register_new(root)
            if registry_values() != expected_values(root):
                raise store.StoreError("Registration did not verify; sender selection unchanged")
        if not before["configured"]:
            write_config(root)
        after = inspect(root)
        if not after["configured"] or not after["registered"]:
            raise store.StoreError("Registration verification failed")
        return {"mode": "enable", **after}


# Preserve the Windows sender itself: retirement changes only the private
# ownership value. No key deletion, new identity, or preference/history edit.
RETIRED_PREFIX = "retired:"


def retired_values(fingerprint):
    if not isinstance(fingerprint,str) or not store.HASH.fullmatch(fingerprint):
        raise store.StoreError("Invalid sender retirement fingerprint")
    values=expected_values("")
    values["AgentNotifierRoot"]=(RETIRED_PREFIX+fingerprint,winreg.REG_SZ)
    return values


def retired_fingerprint(values):
    if not isinstance(values,dict):return None
    marker=values.get("AgentNotifierRoot")
    if not isinstance(marker,tuple) or len(marker)!=2 or not isinstance(marker[0],str):
        return None
    if not marker[0].startswith(RETIRED_PREFIX):return None
    digest=marker[0][len(RETIRED_PREFIX):]
    if not store.HASH.fullmatch(digest):return None
    return digest if values==retired_values(digest) else None


def _retirement_receipt(root):
    from plan_recovery_task import current_user_sid
    pointer=store.pointer(root)
    if pointer["current"] is None:
        raise store.StoreError("Require an activated installation")
    payload={"version":1,"identity":IDENTITY,"root":str(root),
             "sid":current_user_sid(),"generation":pointer["generation"],
             "runtime":pointer["current"]}
    digest=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=True,
                                     separators=(",",":")).encode("ascii")).hexdigest()
    return {**payload,"fingerprint":digest}


def _disabled(root):
    path=config_path(root)
    if path.exists():
        if store.read_json(path)!=CONFIG:
            raise store.StoreError("Foreign sender configuration")
        return False
    return True


def retirement_plan(root):
    root=store.verify_root(root)
    disabled=_disabled(root)
    values=registry_values()
    receipt=_retirement_receipt(root)
    owned=values==expected_values(root)
    retired=retired_fingerprint(values)
    state=("absent" if values is None else "owned" if owned else
           "retired" if retired else "conflicting")
    return {"mode":"retire_plan","registration":state,
            "configured":not disabled,"can_retire":disabled and owned,
            "fingerprint":receipt["fingerprint"] if disabled and owned else None,
            "can_restore_from_receipt":disabled and retired==receipt["fingerprint"],
            "changed":False,"registration_retained":True,
            "quiescence_verified":False}


def _replace_marker(before,after):
    # Recheck the exact inventory on the same open key before changing the
    # single application-owned value. External registry writers are not locked.
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,KEY+chr(92)+IDENTITY,0,
                        winreg.KEY_READ|winreg.KEY_SET_VALUE) as key:
        if _values_from_key(key)!=before:
            raise store.StoreError("Sender registration changed; no replacement")
        value,kind=after["AgentNotifierRoot"]
        winreg.SetValueEx(key,"AgentNotifierRoot",0,kind,value)
        if _values_from_key(key)!=after:
            raise store.StoreError("Sender change did not verify; inspect actual state")


def change_retirement(root,operation,fingerprint,receipt_path,confirmed=False):
    # Reuse the external, no-overwrite receipt writer used by scheduler
    # registration archival; it flushes and verifies before mutation.
    from plan_recovery_task import _receipt_path,_write_receipt
    if (os.name!="nt" or operation not in ("retire","restore")
            or not confirmed or not isinstance(fingerprint,str)
            or not store.HASH.fullmatch(fingerprint)):
        raise store.StoreError("Require reviewed fingerprint and explicit quiescence confirmation")
    root=store.verify_root(root)
    path=_receipt_path(root,receipt_path)
    with store.file_lock(root/"install.lock"):
        if not _disabled(root):
            raise store.StoreError("Disable the dedicated sender before changing ownership")
        receipt=_retirement_receipt(root)
        if receipt["fingerprint"]!=fingerprint:
            raise store.StoreError("Installation or user changed; inspect again")
        owned=expected_values(root)
        retired=retired_values(fingerprint)
        if operation=="retire":
            if registry_values()!=owned:
                raise store.StoreError("Sender ownership not established")
            _write_receipt(path,receipt)
            if not _disabled(root) or _retirement_receipt(root)!=receipt:
                raise store.StoreError("Installation changed during retirement")
            _replace_marker(owned,retired)
        else:
            if store.read_json(path)!=receipt:
                raise store.StoreError("Invalid or foreign sender receipt")
            if registry_values()!=retired:
                raise store.StoreError("Retired sender fingerprint or inventory changed")
            _replace_marker(retired,owned)
        if registry_values()!=(retired if operation=="retire" else owned) or not _disabled(root):
            raise store.StoreError("Sender ownership transition not verified; inspect actual state")
        return {"mode":"retired" if operation=="retire" else "restored",
                "fingerprint":fingerprint,"receipt":str(path),"configured":False,
                "registration_retained":True,"notification_history_modified":False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("operation", choices=["plan", "enable", "disable", "retire-plan", "retire", "restore"])
    parser.add_argument("--expect-fingerprint")
    parser.add_argument("--receipt",type=Path)
    parser.add_argument("--confirm-quiescent",action="store_true")
    a = parser.parse_args()
    try:
        root=a.root.absolute()
        if a.operation=="retire-plan":
            result=retirement_plan(root)
        elif a.operation in ("retire","restore"):
            result=change_retirement(root,a.operation,a.expect_fingerprint,a.receipt,a.confirm_quiescent)
        else:
            result=configure(root,a.operation)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
