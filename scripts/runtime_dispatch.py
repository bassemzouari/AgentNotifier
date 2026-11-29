"""Stable launcher installed under the explicit runtime root's bin directory."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
import types

sys.dont_write_bytecode = True


def load_store(root):
    """Load the exact verified bootstrap bytes, not a potentially stale pyc."""
    with (root / "agent-notifier-install.json").open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Oversized bootstrap metadata")
    marker = json.loads(raw)
    helper = root / "bin/_agent_runtime.py"
    with helper.open("rb") as stream:
        source = stream.read(1024 * 1024 + 1)
    if len(source) > 1024 * 1024:
        raise ValueError("Oversized runtime helper")
    if hashlib.sha256(source).hexdigest() != marker["bootstrap"]["_agent_runtime.py"]:
        raise ValueError("Runtime helper checksum mismatch")
    # The local installation manifest is a consistency check, not a signature.
    # Execute exactly the bytes that passed verification, with no pyc lookup.
    store = types.ModuleType("_agent_runtime")
    store.__file__ = str(helper)
    exec(compile(source, str(helper), "exec"), store.__dict__)
    return store


def main():
    entry = Path(__file__).name
    root = Path(__file__).absolute().parent.parent
    is_hook = entry == "agent_notify_native.py" and sys.argv[1:2] == ["hook"]
    try:
        store = load_store(root)
        release = store.active_release(root, entry)
    except Exception as exc:
        # Bootstrap or integrity failure must not block an observational hook.
        # Do not suppress errors from an actual selected runtime invocation.
        if is_hook:
            print('{"decision":"stop"}' if sys.argv[2:3] == ["antigravity"] else "{}")
            return 0
        print(json.dumps({"error": type(exc).__name__,
                          "message": "Runtime selection failed; inspect installation status"}),
              file=sys.stderr)
        return 1
    os.environ["AGENT_NOTIFIER_STATE_DIR"] = str(root / "notification-state")
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    sys.path.insert(0, str(release / "bin"))
    runpy.run_path(str(release / "bin" / entry), run_name="__main__")
    return 0


def legacy_import():
    root = Path(__file__).absolute().parent.parent
    store = load_store(root)
    store.verify_root(root, "agent_notify_native.py")
    release, manifest = store.verify_release(root, "0.0.0-legacy")
    payload = release / "bin/agent_notify_native.py"
    source = payload.read_bytes()
    if hashlib.sha256(source).hexdigest() != manifest["files"][payload.name]:
        raise ValueError("Legacy import checksum mismatch")
    # The original wrapper expects the native module API, not a CLI.
    globals()["__file__"] = str(payload)
    exec(compile(source, str(payload), "exec"), globals())


if __name__ == "__main__":
    sys.exit(main())
elif __name__ == "agent_notify_native":
    legacy_import()
