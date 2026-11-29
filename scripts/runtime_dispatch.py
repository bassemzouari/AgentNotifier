"""Stable launcher installed under the explicit runtime root's bin directory."""
import json
import os
from pathlib import Path
import runpy
import sys

sys.dont_write_bytecode = True
from _agent_runtime import active_release, StoreError

def main():
    entry = Path(__file__).name
    root = Path(__file__).absolute().parent.parent
    is_hook = entry == "agent_notify_native.py" and sys.argv[1:2] == ["hook"]
    try:
        release = active_release(root)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Notification hooks are observational: a broken deployment cannot
        # block a coding agent or grant permissions.
        if is_hook:
            print('{"decision":"stop"}' if sys.argv[2:3] == ["antigravity"] else "{}")
            return 0
        print(json.dumps({"error": str(exc) if isinstance(exc, StoreError)
                          else type(exc).__name__}), file=sys.stderr)
        return 1
    # A version selected at dispatch remains pinned for this invocation.
    # State is shared between versions in this installation, not the checkout.
    os.environ["AGENT_NOTIFIER_STATE_DIR"] = str(root / "notification-state")
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    sys.path.insert(0, str(release / "bin"))
    runpy.run_path(str(release / "bin" / entry), run_name="__main__")
    return 0

if __name__ == "__main__":
    sys.exit(main())
