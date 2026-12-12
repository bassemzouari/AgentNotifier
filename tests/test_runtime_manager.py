"""Versioned runtime acceptance; every installation is a disposable fixture."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import runtime_manager as m
import runtime_store as store
import configure_native as config


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agent-notifier-runtime-")
        self.base = Path(self.temp.name)
        self.root = self.base / "install with spaces"
        self.source = self.base / "source"
        (self.source / "bin").mkdir(parents=True)
        self.home = self.base / "fixture home"
        self.home.mkdir()
        self.make_source("first")
        m.initialize(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def make_source(self, label):
        # Synthetic scripts expose their selected version and state path.
        code = f"""
import os, sys, json, time
print({label!r}, flush=True)
if sys.argv[1:2] == ["wait"]:
    time.sleep(1.5)
print(json.dumps({{"state":os.environ["AGENT_NOTIFIER_STATE_DIR"],
                  "args":sys.argv[1:]}}), flush=True)
"""
        for name in store.FILES[:2]:
            (self.source / "bin" / name).write_text(code, encoding="utf-8")
        (self.source / "bin" / store.FILES[2]).write_bytes(label.encode())

    def stage(self, version):
        return m.stage(self.root, version, self.source, release_format=1)

    def invoke(self, name="agent-notify.py", *args):
        env = dict(os.environ, AGENT_NOTIFIER_STATE_DIR=str(self.base / "wrong-state"))
        return subprocess.run([sys.executable, str(self.root / "bin" / name), *args],
                              env=env, text=True, capture_output=True, timeout=10)

    def first(self):
        self.stage("0.2.0-dev.1")
        return m.activate(self.root, "0.2.0-dev.1", 0)

    def second(self):
        self.make_source("second")
        self.stage("0.2.0-dev.2")

    def test_unmanaged_root_never_adopted(self):
        existing = self.base / "existing"
        existing.mkdir()
        marker = existing / "unrelated.txt"
        marker.write_text("preserve")
        with self.assertRaises(OSError):
            m.initialize(existing)
        self.assertEqual(list(existing.iterdir()), [marker])

    def test_init_is_idempotent_and_unactivated_fails(self):
        self.assertEqual(m.initialize(self.root), {"initialized": False})
        self.assertIsNone(m.status(self.root)["current"])
        self.assertNotEqual(self.invoke().returncode, 0)
        hook = self.invoke("agent_notify_native.py", "hook", "claude", "Stop")
        self.assertEqual(hook.returncode, 0)
        self.assertEqual(json.loads(hook.stdout), {})

    def test_current_source_stage_defaults_to_extended_inventory(self):
        with self.assertRaises(OSError):
            m.stage(self.root,"0.8.2-rc.1",self.source)
        self.assertFalse((self.root/"releases/0.8.2-rc.1").exists())
        (self.source/"bin/agent_notify_acpx.mjs").write_bytes(b"export {};")
        m.stage(self.root,"0.8.2-rc.1",self.source)
        _,manifest=m.verify_release(self.root,"0.8.2-rc.1")
        self.assertEqual(manifest["format"],2)
        self.assertIn("agent_notify_acpx.mjs",manifest["files"])

    def test_stage_idempotent_and_collision_refused(self):
        self.assertTrue(self.stage("0.2.0-dev.1")["staged"])
        self.assertFalse(self.stage("0.2.0-dev.1")["staged"])
        self.make_source("different")
        with self.assertRaises(store.StoreError):
            self.stage("0.2.0-dev.1")
        self.assertIsNone(m.status(self.root)["current"])

    def test_activation_rollback_and_stable_launchers(self):
        original = (self.root / "bin/agent-notify.py").read_bytes()
        self.assertEqual(self.first()["generation"], 1)
        first = self.invoke("agent-notify.py", "example")
        self.assertEqual(first.returncode, 0, first.stderr)
        label, payload = first.stdout.splitlines()
        self.assertEqual(label, "first")
        self.assertEqual(json.loads(payload)["state"], str(self.root / "notification-state"))
        self.assertEqual(json.loads(payload)["args"], ["example"])
        self.second()
        self.assertEqual(m.activate(self.root, "0.2.0-dev.2", 1)["generation"], 2)
        self.assertEqual(self.invoke().stdout.splitlines()[0], "second")
        self.assertEqual(m.rollback(self.root, 2)["generation"], 3)
        self.assertEqual(self.invoke().stdout.splitlines()[0], "first")
        self.assertEqual((self.root / "bin/agent-notify.py").read_bytes(), original)

    def test_stale_activation_generation_rejected(self):
        self.first()
        self.second()
        with self.assertRaises(store.StoreError):
            m.activate(self.root, "0.2.0-dev.2", 0)
        self.assertEqual(m.status(self.root)["current"], "0.2.0-dev.1")

    def test_corrupted_release_and_recovery(self):
        self.first()
        self.second()
        m.activate(self.root, "0.2.0-dev.2", 1)
        (self.root / "releases/0.2.0-dev.2/bin/agent-notify.py").write_text("tampered")
        self.assertFalse(m.status(self.root)["active_valid"])
        self.assertNotEqual(self.invoke().returncode, 0)
        hook = self.invoke("agent_notify_native.py", "hook", "antigravity", "Stop")
        self.assertEqual(hook.returncode, 0)
        self.assertEqual(json.loads(hook.stdout), {"decision": "stop"})
        m.rollback(self.root, 2)
        self.assertEqual(self.invoke().stdout.splitlines()[0], "first")

    def test_unexpected_release_files_rejected(self):
        self.first()
        self.second()
        (self.root / "releases/0.2.0-dev.2/bin/foreign.py").touch()
        with self.assertRaises(store.StoreError):
            m.activate(self.root, "0.2.0-dev.2", 1)
        self.assertEqual(self.invoke().stdout.splitlines()[0], "first")

    def test_invalid_version_rejected(self):
        for value in ("../escape", "1.0.0/elsewhere", "CON", "0.2.0-", "0.2.0+meta"):
            with self.subTest(value=value), self.assertRaises(store.StoreError):
                self.stage(value)

    def test_running_invocation_is_pinned(self):
        self.first()
        self.second()
        with subprocess.Popen([sys.executable, str(self.root / "bin/agent-notify.py"), "wait"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
            self.assertEqual(proc.stdout.readline().strip(), "first")
            m.activate(self.root, "0.2.0-dev.2", 1)
            self.assertEqual(self.invoke().stdout.splitlines()[0], "second")
            rest, err = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0, err)
            self.assertEqual(json.loads(rest)["args"], ["wait"])

    def test_lock_serializes_processes(self):
        self.first()
        with store.locked(self.root):
            child = subprocess.run([sys.executable, str(SCRIPTS / "runtime_manager.py"),
                                    "--root", str(self.root), "activate", "0.2.0-dev.1",
                                    "--expect-generation", "1"], capture_output=True, timeout=10)
            self.assertNotEqual(child.returncode, 0)
        self.assertEqual(m.activate(self.root, "0.2.0-dev.1", 1)["generation"], 1)

    def test_missing_helper_hook_is_neutral(self):
        self.first()
        (self.root / "bin/_agent_runtime.py").unlink()
        self.assertNotEqual(self.invoke().returncode, 0)
        hook = self.invoke("agent_notify_native.py", "hook", "claude", "Stop")
        self.assertEqual(hook.returncode, 0)
        self.assertEqual(json.loads(hook.stdout), {})

    def test_tampered_helper_is_not_executed(self):
        self.first()
        sentinel = self.base / "unexpected-execution"
        helper = self.root / "bin/_agent_runtime.py"
        helper.write_text(f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\n", encoding="utf-8")
        self.assertNotEqual(self.invoke().returncode, 0)
        hook = self.invoke("agent_notify_native.py", "hook", "antigravity", "Stop")
        self.assertEqual(hook.returncode, 0)
        self.assertEqual(json.loads(hook.stdout), {"decision": "stop"})
        self.assertFalse(sentinel.exists())

    def test_invalid_helper_with_matching_hash_is_neutral(self):
        self.first()
        helper = self.root / "bin/_agent_runtime.py"
        helper.write_text("invalid python!", encoding="utf-8")
        path = self.root / store.MARKER
        marker = json.loads(path.read_text(encoding="utf-8"))
        marker["bootstrap"]["_agent_runtime.py"] = store.hash_file(helper)
        path.write_text(json.dumps(marker), encoding="utf-8")
        self.assertNotEqual(self.invoke().returncode, 0)
        hook = self.invoke("agent_notify_native.py", "hook", "claude", "Stop")
        self.assertEqual(hook.returncode, 0)
        self.assertEqual(json.loads(hook.stdout), {})

    def test_duplicate_pointer_refused(self):
        self.first()
        path = self.root / "current.json"
        path.write_text('{"generation":1,"generation":2,"current":"0.2.0-dev.1","previous":null}', encoding="utf-8")
        self.assertNotEqual(self.invoke().returncode, 0)
        with self.assertRaises(store.StoreError):
            m.status(self.root)

    def test_hook_plan_uses_stable_paths(self):
        self.first()
        plans = config.plan(self.home, self.root, list(config.INVENTORY), sys.executable)
        self.assertEqual(len(plans), 5)
        rendered = plans[0].after.decode()
        self.assertIn("agent_notify_native.py", rendered)
        self.assertNotIn("0.2.0-dev.1", rendered)
        result = config.apply(self.home, self.root, list(config.INVENTORY), sys.executable)
        self.second()
        m.activate(self.root, "0.2.0-dev.2", 1)
        self.assertEqual(config.apply(self.home, self.root, list(config.INVENTORY), sys.executable),
                         {"transaction": None, "changes": []})
        config.rollback(self.home, result["transaction"])


if __name__ == "__main__":
    unittest.main()
