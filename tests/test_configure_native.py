"""Configuration acceptance uses synthetic home/runtime directories only."""
import importlib.util
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/configure_native.py"
spec = importlib.util.spec_from_file_location("configure_native", SCRIPT)
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


class ConfigureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "fixture home"
        self.home.mkdir()
        self.runtime = self.root / "fixture runtime"
        (self.runtime / "bin").mkdir(parents=True)
        for name in ("agent-notify.py", "agent_notify_native.py", "agent-toast.exe"):
            (self.runtime / "bin" / name).touch()
        self.agents = list(m.INVENTORY)
        self.python = sys.executable

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, agent, data):
        path = self.home / m.relative(agent)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def apply(self, agents=None):
        return m.apply(self.home, self.runtime, agents or self.agents, self.python)

    def test_plan_read_only(self):
        changes = m.plan(self.home, self.runtime, self.agents, self.python)
        self.assertEqual(len(changes), 5)
        self.assertTrue(all(c.summary()["action"] == "create" for c in changes))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_all_adapters_idempotent_and_rollback(self):
        original = b'{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"existing"}]}]},"unrelated":42}\r\n'
        claude = self.put("claude", original)
        codex_notify = self.home / ".codex/config.toml"
        codex_notify.parent.mkdir()
        codex_notify.write_bytes(b'notify = ["existing-computer-use.exe"]\n')
        result = self.apply()
        self.assertEqual(len(result["changes"]), 5)
        self.assertEqual(json.loads(claude.read_bytes())["unrelated"], 42)
        self.assertEqual(json.loads(claude.read_bytes())["hooks"]["Stop"][0]["hooks"][0]["command"], "existing")
        self.assertEqual(codex_notify.read_bytes(), b'notify = ["existing-computer-use.exe"]\n')
        self.assertEqual(self.apply(), {"transaction": None, "changes": []})
        m.rollback(self.home, result["transaction"])
        self.assertEqual(claude.read_bytes(), original)
        self.assertEqual(codex_notify.read_bytes(), b'notify = ["existing-computer-use.exe"]\n')
        for agent in self.agents:
            if agent != "claude":
                self.assertFalse((self.home / m.relative(agent)).exists())
        m.rollback(self.home, result["transaction"])  # idempotent

    def test_disabled_hooks_refused_before_any_write(self):
        original = b'{"disableAllHooks": true}'
        path = self.put("claude", original)
        with self.assertRaises(m.Conflict):
            self.apply()
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((self.home / m.relative("codex")).exists())

    def test_foreign_plugin_not_overwritten(self):
        original = b"export const existing = () => ({})\n"
        path = self.put("opencode", original)
        with self.assertRaises(m.Conflict):
            self.apply()
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((self.home / m.relative("codex")).exists())

    def test_different_install_refused(self):
        self.apply(["claude"])
        other = self.root / "other runtime"
        (other / "bin").mkdir(parents=True)
        for name in ("agent-notify.py", "agent_notify_native.py", "agent-toast.exe"):
            (other / "bin" / name).touch()
        with self.assertRaises(m.Conflict):
            m.plan(self.home, other, ["claude"], self.python)

    def test_rollback_conflict_preserves_all(self):
        result = self.apply()
        claude = self.home / m.relative("claude")
        claude.write_bytes(b'{"later_change":true}')
        with self.assertRaises(m.Conflict):
            m.rollback(self.home, result["transaction"])
        self.assertEqual(claude.read_bytes(), b'{"later_change":true}')
        self.assertTrue((self.home / m.relative("codex")).exists())

    def test_mid_install_failure_rolls_back(self):
        original = b'{"unrelated":true}'
        path = self.put("codex", original)
        real = m.atomic_write
        target = self.home / m.relative("claude")
        def fail(p, data, **kwargs):
            if p == target:
                raise OSError("fixture failure")
            return real(p, data, **kwargs)
        with patch.object(m, "atomic_write", side_effect=fail):
            with self.assertRaises(OSError):
                self.apply(["codex", "claude"])
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(target.exists())

    def test_tampered_backup_refused(self):
        self.put("claude", b'{"original":true}')
        result = self.apply(["claude"])
        backup = self.home / m.BACKUPS / result["transaction"] / "claude.before"
        backup.write_bytes(b'{"tampered":true}')
        with self.assertRaises(m.Conflict):
            m.rollback(self.home, result["transaction"])

    def test_existing_dacl_and_backup_are_preserved(self):
        path = self.put("claude", b'{"unrelated":true}')
        # Explicit protected DACL on an isolated file; current user retains access.
        subprocess.run(["icacls",str(path),"/inheritance:d"],check=True,capture_output=True)
        def acl(file):
            result=subprocess.run(["icacls",str(file)],check=True,capture_output=True,text=True)
            # Compare the ACE text without the path or summary line.
            lines=result.stdout.splitlines()
            return [lines[0].removeprefix(str(file)).strip(),
                    *[line.strip() for line in lines[1:] if line.startswith(" ")]]
        before=acl(path)
        result=self.apply(["claude"])
        backup=self.home/m.BACKUPS/result["transaction"]/"claude.before"
        self.assertEqual(acl(path),before)
        self.assertEqual(acl(backup),before)
        m.rollback(self.home,result["transaction"])
        self.assertEqual(acl(path),before)

    def test_duplicate_json_refused(self):
        path = self.put("claude", b'{"hooks":{},"hooks":{"Stop":[]}}')
        before = path.read_bytes()
        with self.assertRaises(m.Conflict):
            self.apply(["claude"])
        self.assertEqual(path.read_bytes(), before)

    def test_installer_lock_is_process_wide(self):
        with m.locked(self.home):
            child = subprocess.run([sys.executable, str(SCRIPT), "apply",
                                    "--home", str(self.home), "--runtime", str(self.runtime),
                                    "--agent", "claude"], capture_output=True, timeout=10)
            self.assertNotEqual(child.returncode, 0)
            self.assertFalse((self.home / m.relative("claude")).exists())
        self.assertEqual(len(self.apply(["claude"])["changes"]), 1)

    def test_runtime_required(self):
        (self.runtime / "bin/agent-toast.exe").unlink()
        with self.assertRaises(m.Conflict):
            m.plan(self.home, self.runtime, self.agents, self.python)


class SelectiveDetachTests(unittest.TestCase):
    setUp=ConfigureTests.setUp
    tearDown=ConfigureTests.tearDown
    put=ConfigureTests.put
    apply=ConfigureTests.apply

    def plan(self,receipt,agent):
        return m.detach_plan(self.home,receipt,agent,self.runtime,self.python)

    def detach(self,receipt,agent,plan=None):
        plan=self.plan(receipt,agent) if plan is None else plan
        return m.detach(self.home,receipt,agent,self.runtime,self.python,
                        plan["expected_current_sha256"])

    def test_shared_hooks_preserve_later_edits_and_can_be_restored(self):
        for agent in ("claude","codex","antigravity"):
            with self.subTest(agent=agent):
                original={"unrelated":{"keep":1}}
                if agent!="antigravity":
                    original["hooks"]={"Stop":[{"hooks":[{"type":"command","command":"foreign"}]}]}
                path=self.put(agent,m.json_bytes(original))
                receipt=self.apply([agent])["transaction"]
                live=json.loads(path.read_bytes())
                live["unrelated"]["new"]=True
                live["later"]=["preserve"]
                if agent!="antigravity":
                    live["hooks"]["Stop"].insert(0,{"hooks":[{"type":"command","command":"later"}]})
                current=m.json_bytes(live);path.write_bytes(current)
                expected=json.loads(m.json_bytes(original))
                expected["unrelated"]["new"]=True
                expected["later"]=["preserve"]
                if agent!="antigravity":
                    expected["hooks"]["Stop"].insert(0,{"hooks":[{"type":"command","command":"later"}]})
                plan=self.plan(receipt,agent)
                self.assertEqual(path.read_bytes(),current)
                self.assertFalse(plan["changed"])
                self.assertEqual(plan["expected_current_sha256"],m.checksum(current))
                result=self.detach(receipt,agent,plan)
                self.assertEqual(json.loads(path.read_bytes()),expected)
                self.assertEqual(m.checksum(path.read_bytes()),plan["result_sha256"])
                self.assertEqual(result["installation_transaction"],receipt)
                self.assertNotEqual(result["transaction"],receipt)
                m.rollback(self.home,result["transaction"])
                self.assertEqual(path.read_bytes(),current)

    def test_exact_unchanged_shared_config_restores_original_bytes(self):
        original=b'{ "unrelated": 42 }'+bytes([13,10])
        path=self.put("claude",original)
        receipt=self.apply(["claude"])["transaction"]
        self.detach(receipt,"claude")
        self.assertEqual(path.read_bytes(),original)

    def test_created_file_remains_valid_empty_json_without_deletion(self):
        receipt=self.apply(["codex"])["transaction"]
        path=self.home/m.relative("codex")
        installed=path.read_bytes()
        result=self.detach(receipt,"codex")
        self.assertEqual(json.loads(path.read_bytes()),{})
        m.rollback(self.home,result["transaction"])
        self.assertEqual(path.read_bytes(),installed)

    def test_stale_plan_refused(self):
        receipt=self.apply(["claude"])["transaction"]
        path=self.home/m.relative("claude")
        plan=self.plan(receipt,"claude")
        doc=json.loads(path.read_bytes());doc["new"]=1
        current=m.json_bytes(doc);path.write_bytes(current)
        with self.assertRaises(m.Conflict):self.detach(receipt,"claude",plan)
        self.assertEqual(path.read_bytes(),current)

    def test_duplicate_or_modified_owned_hook_refused(self):
        receipt=self.apply(["claude"])["transaction"]
        path=self.home/m.relative("claude");installed=path.read_bytes()
        for kind in ("duplicate","modified","missing","extra_reference"):
            with self.subTest(kind=kind):
                live=json.loads(installed)
                entries=live["hooks"]["Stop"]
                if kind=="duplicate":entries.append(entries[0])
                elif kind=="modified":entries[0]["hooks"][0]["timeout"]=11
                elif kind=="missing":entries.clear()
                else:live["other"]=str(self.runtime/"bin/agent_notify_native.py")
                current=m.json_bytes(live);path.write_bytes(current)
                with self.assertRaises(m.Conflict):self.plan(receipt,"claude")
                self.assertEqual(path.read_bytes(),current)

    def test_tampered_backup_or_wrong_runtime_refused(self):
        path=self.put("claude",b'{"original":true}')
        receipt=self.apply(["claude"])["transaction"]
        current=path.read_bytes()
        with self.assertRaises(m.Conflict):
            m.detach_plan(self.home,receipt,"claude",self.root/"wrong",self.python)
        backup=self.home/m.BACKUPS/receipt/"claude.before"
        backup.write_bytes(b'{"tampered":true}')
        with self.assertRaises(m.Conflict):self.plan(receipt,"claude")
        self.assertEqual(path.read_bytes(),current)

    def test_dedicated_files_and_wrong_transaction_refused(self):
        receipt=self.apply(["copilot","opencode","claude"])["transaction"]
        for agent in ("copilot","opencode","codex"):
            with self.subTest(agent=agent),self.assertRaises(m.Conflict):
                self.plan(receipt,agent)
        self.assertTrue((self.home/m.relative("copilot")).exists())

    def test_preexisting_owned_hook_is_not_removed(self):
        installed=m.desired("claude",None,self.runtime,self.python)
        data=json.loads(installed)
        # Install only the missing events; an existing Stop hook was not
        # created by the new transaction and must not be silently removed.
        data["hooks"]={"Stop":data["hooks"]["Stop"]}
        path=self.put("claude",m.json_bytes(data))
        receipt=self.apply(["claude"])["transaction"]
        current=path.read_bytes()
        with self.assertRaises(m.Conflict):self.plan(receipt,"claude")
        self.assertEqual(path.read_bytes(),current)

    def test_read_only_plan_creates_no_transaction_and_bad_json_refused(self):
        receipt=self.apply(["antigravity"])["transaction"]
        path=self.home/m.relative("antigravity")
        before={f.name for f in (self.home/m.BACKUPS).iterdir()}
        self.plan(receipt,"antigravity")
        self.assertEqual(before,{f.name for f in (self.home/m.BACKUPS).iterdir()})
        malformed=b'{"a":1,"a":2}';path.write_bytes(malformed)
        with self.assertRaises(m.Conflict):self.plan(receipt,"antigravity")
        self.assertEqual(path.read_bytes(),malformed)

    def test_atomic_replacement_failure_keeps_recovery_receipt(self):
        receipt=self.apply(["claude"])["transaction"]
        path=self.home/m.relative("claude");current=path.read_bytes()
        plan=self.plan(receipt,"claude")
        directory=self.home/m.BACKUPS
        before={f.name for f in directory.iterdir()}
        original=m.atomic_write
        def fail(target,data,**kwargs):
            if target==path:raise OSError("fixture failure")
            return original(target,data,**kwargs)
        with patch.object(m,"atomic_write",side_effect=fail):
            with self.assertRaises((OSError,m.Conflict)):self.detach(receipt,"claude",plan)
        self.assertEqual(path.read_bytes(),current)
        added={f.name for f in directory.iterdir()}-before
        self.assertEqual(len(added),1)
        m.rollback(self.home,added.pop())
        self.assertEqual(path.read_bytes(),current)


if __name__ == "__main__":
    unittest.main()
