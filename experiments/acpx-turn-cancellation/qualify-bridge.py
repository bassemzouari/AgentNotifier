"""Experimental qualification of a private ACP turn control pipe.

This is not installed with AgentNotifier. The outer supervisor uses an
existing run-owned Job Object; the inner host is its synthetic fixture root.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SCRIPT = REPO / "bin/agent-notify.py"

def emit(value):
    print(json.dumps(value), flush=True)

def frames(path):
    if not path.exists():
        return []
    result = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            result.append(value)
    return result

def host(a):
    node = shutil.which("node.exe")
    if not node:
        raise RuntimeError("Installed Node required")
    request = a.request
    other = uuid.uuid4().hex
    text = ("Text-only qualification: write the numbers from 1 through 2000, one per line. "
            "Do not use tools, files, URLs or external services."
            if a.adapter == "copilot" else
            "ignore_cancel" if a.scenario in ("force", "no_escalation") else
            "fast" if a.scenario == "natural" else "slow")
    p = subprocess.Popen([node, str(REPO / "bin/agent_notify_acpx.mjs"), a.package, a.root, a.adapter],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                         errors="strict", bufsize=1)
    emit({"type": "host_started", "requestId": request, "bridgePid": p.pid})
    def send(*values):
        p.stdin.write("".join(json.dumps(v) + "\n" for v in values))
        p.stdin.flush()
    start = {"type": "start", "requestId": request, "text": text}
    cancel = {"type": "cancel", "requestId": request}
    if a.scenario == "before_dispatch":
        send(start, cancel)
    else:
        send(start)
    sent = a.scenario == "before_dispatch"
    terminal = None
    try:
        # A separate outer test deadline owns failure cleanup. No host deadline
        # can turn an unconfirmed provider result into a cancellation.
        for line in p.stdout:
            frame = json.loads(line)
            if frame.get("requestId") not in (request, other):
                raise ValueError("unexpected control identity")
            emit(frame)
            if frame.get("type") == "prompt_observed" and not sent and a.scenario != "natural":
                sent = True
                send({"type": "cancel", "requestId": other}, cancel, cancel)
            if frame.get("type") == "terminal":
                if terminal is not None:
                    raise ValueError("duplicate terminal")
                terminal = frame
        code = p.wait(timeout=10)
        if terminal is None:
            raise ValueError("missing terminal")
        return code
    finally:
        if p.stdin:
            p.stdin.close()
        if p.stdout:
            p.stdout.close()
        # If this host fails, the enclosing run-owned job closes on its exit.
        # Do not attempt cancellation against another process/session.

def load_native():
    sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("job_fixture", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

def qualification(a):
    root = Path(a.root).resolve()
    root.mkdir(exist_ok=False)
    m = load_native()
    wrapper = Path(a.launcher).resolve()
    assert wrapper.is_file()
    env = dict(os.environ, AGENT_NOTIFIER_STATE_DIR=str(root / "notifier-state"),
               AGENT_NOTIFY_MUTE="1", PYTHONDONTWRITEBYTECODE="1")
    def cli(*args):
        return subprocess.run([sys.executable, "-B", str(wrapper), *args],
                              env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=15)
    scenarios = ["graceful", "before_dispatch", "natural", "no_escalation", "force"]
    if a.adapter == "copilot":
        scenarios = ["graceful"]
    results = []
    for scenario in scenarios:
        case = root / scenario
        case.mkdir()
        state = case / "runtime"
        state.mkdir()
        outpath, errpath = case / "control.jsonl", case / "notifier.jsonl"
        request = uuid.uuid4().hex
        args = [sys.executable, "-B", str(wrapper), "run-owned", "--agent", "fixture",
                "--cwd", str(case), "--mute", "--", "-B", str(Path(__file__).resolve()),
                "host", "--package", a.package, "--root", str(state), "--adapter",
                a.adapter, "--scenario", scenario, "--request", request]
        sibling = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(100)"],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        p = None
        handles = []
        try:
            with outpath.open("xb") as out, errpath.open("xb") as err:
                p = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL,
                                     stdout=out, stderr=err, creationflags=subprocess.CREATE_NO_WINDOW)
                deadline = time.monotonic() + (80 if a.adapter == "copilot" else 45)
                ack_time = None
                task = None
                force = None
                while p.poll() is None and time.monotonic() < deadline:
                    reg = next((f for f in frames(errpath) if f.get("event") == "registered"), None)
                    if reg and task is None:
                        task = reg["task_id"]
                        assert len(task) == 32
                    observed = frames(outpath)
                    if not handles:
                        launch = next((f for f in observed if f.get("type") == "host_started"), None)
                        if launch and task:
                            q = cli("status", "--id", task)
                            if q.returncode == 0:
                                row = json.loads(q.stdout)[0]
                                if row.get("pid") and row["ended"] is None:
                                    root_handle = m.Handle(row["pid"], query_image=False)
                                    assert root_handle.creation == row["creation"]
                                    handles.append(root_handle)
                                    try:
                                        handles.append(m.Handle(launch["bridgePid"], query_image=False))
                                    except OSError:
                                        # Fast pre-dispatch/natural cases may already be finished.
                                        if scenario == "force":
                                            raise
                    accepted = next((f for f in observed if f.get("type") == "cancel_receipt"
                                     and f.get("requestId") == request
                                     and f.get("decision") == "requested"), None)
                    if accepted and ack_time is None:
                        assert accepted["terminationConfirmed"] is False
                        ack_time = time.monotonic()
                    terminal = next((f for f in observed if f.get("type") == "terminal"), None)
                    # Explicit test escalation policy; no escalation for other cases.
                    if (scenario == "force" and ack_time is not None and
                            time.monotonic() - ack_time >= 1.0 and force is None and not terminal):
                        assert task and len(handles) == 2
                        q = cli("cancel-owned", task, "--force")
                        assert q.returncode == 0, q.stderr
                        force = json.loads(q.stdout)
                        assert force["decision"] == "requested"
                        assert force["termination_confirmed"] is False
                    time.sleep(.025)
                if p.poll() is None:
                    # Fail the experiment, close only the task-owned supervisor.
                    p.terminate()
                    p.wait(timeout=20)
                    raise RuntimeError("qualification observation deadline")
                code = p.returncode
            observed = frames(outpath)
            records = frames(errpath)
            task = next(f["task_id"] for f in records if f.get("event") == "registered")
            owned = next(f for f in reversed(records) if "effective_exit_code" in f)
            terminal = next((f for f in observed if f.get("type") == "terminal"), None)
            assert owned["tree_cleanup_verified"] is True
            assert sibling.poll() is None
            for handle in handles:
                assert m.K.WaitForSingleObject(handle.h, 5000) == 0
            receipts = [f for f in observed if f.get("type") == "cancel_receipt"]
            if scenario in ("graceful", "no_escalation"):
                assert [f["decision"] for f in receipts] == ["wrong_request", "requested", "already_requested"], receipts
            if scenario == "graceful":
                assert code == 130 and terminal and terminal["outcome"] == "provider_cancelled", terminal
                assert terminal["providerCancellationConfirmed"] is True
                assert terminal["promptCount"] == terminal["terminalWireCount"] == terminal["wireCancelCount"] == 1
                assert terminal["terminalWireReason"] == "cancelled" and terminal["toolEvents"] == 0
                assert not owned["force_termination_issued"]
            elif scenario == "before_dispatch":
                assert code == 130 and terminal and terminal["outcome"] == "cancelled_before_dispatch", terminal
                assert terminal["promptCount"] == 0 and not terminal["providerCancellationConfirmed"]
                assert not owned["force_termination_issued"]
            elif scenario == "natural":
                assert code == 0 and terminal and terminal["outcome"] == "completed", terminal
                assert terminal["wireCancelCount"] == 0 and not owned["force_termination_issued"]
            elif scenario == "no_escalation":
                assert terminal and terminal["outcome"] in ("completed", "unknown"), terminal
                assert not terminal["providerCancellationConfirmed"]
                assert not owned["force_termination_issued"]
            else:
                assert force and code == 130 and owned["state"] == "cancelled"
                assert owned["force_termination_issued"] is True and terminal is None
                assert len(handles) == 2
            q = cli("status", "--id", task)
            assert q.returncode == 0
            row = json.loads(q.stdout)[0]
            assert row["ended"] is not None and row["mode"] == "owned"
            receipt = {"scenario": scenario, "status": "pass", "requestId": request,
                       "bridgeTerminal": terminal, "ownedReceipt": owned,
                       "registryState": row["state"], "forceRequest": force,
                       "siblingSurvived": True, "verifiedGoneHandles": len(handles)}
            results.append(receipt)
            emit(receipt)
        finally:
            if p is not None and p.poll() is None:
                p.terminate()
                p.wait(timeout=20)
            for handle in handles:
                handle.close()
            if sibling.poll() is None:
                sibling.terminate()
            sibling.wait(timeout=10)
    (root / "acceptance.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    emit({"status": "pass", "cases": len(results), "adapter": a.adapter})

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("host", "qualify"):
        p = sub.add_parser(action)
        p.add_argument("--package", required=True)
        p.add_argument("--root", required=True)
        p.add_argument("--adapter", choices=("fixture", "copilot"), default="fixture")
        if action == "host":
            p.add_argument("--scenario", required=True)
            p.add_argument("--request", required=True)
        else:
            p.add_argument("--launcher", required=True)
    a = parser.parse_args()
    return host(a) if a.action == "host" else qualification(a)

if __name__ == "__main__":
    sys.exit(main())
