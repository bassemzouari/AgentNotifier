"""Plan or explicitly enable/disable the dedicated per-user toast sender.

Disable switches future notifications back to the legacy sender. It does not
delete notification history or reset Windows notification preferences.
"""
import argparse
import ctypes as C
from ctypes import wintypes as W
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


def registry_values():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY + "\\" + IDENTITY) as key:
            count = winreg.QueryInfoKey(key)
            if count[0]:
                raise store.StoreError("Sender registration contains unexpected subkeys")
            values = {name: (value, kind) for name, value, kind in
                      (winreg.EnumValue(key, i) for i in range(count[1]))}
            return values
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("operation", choices=["plan", "enable", "disable"])
    a = parser.parse_args()
    try:
        print(json.dumps(configure(a.root.absolute(), a.operation)))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
