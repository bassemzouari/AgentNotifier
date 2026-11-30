"""Isolated notification identity and fixed-action tests (no registry writes)."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import winreg
from contextlib import nullcontext
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "bin")]
import configure_toast_identity as configure
import agent_notify_native as native
import runtime_store as store


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "notification-state").mkdir()
        self.db = self.root / "notification-state/tasks.sqlite3"
        self.config = self.db.parent / "toast-identity.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_config_preserves_exact_legacy_helper_arguments(self):
        self.assertEqual(native.toast_command("helper.exe", self.db, "tag", "title", "body"),
                         ["helper.exe", "tag", "title", "body"])

    def test_dedicated_config_routes_only_to_fixed_identity(self):
        self.config.write_text(json.dumps(configure.CONFIG), encoding="utf-8")
        self.assertEqual(native.toast_command("helper.exe", self.db, "tag", "title", "body"),
                         ["helper.exe", "--identity", configure.IDENTITY, "tag", "title", "body"])

    def test_invalid_config_does_not_fall_back_or_accept_other_apps(self):
        for text in ('{"identity":"Microsoft.PowerShell"}', '{"identity":"AgentNotifier.Desktop","action":"cmd.exe"}',
                     '{"identity":"AgentNotifier.Desktop","identity":"AgentNotifier.Desktop"}',
                     '[]', '{}', 'x'*4097, '{"identity":5}', '{"identity":"AgentNotifier.Fixture.evil"}'):
            self.config.write_text(text, encoding="utf-8")
            with self.subTest(text=text[:80]), self.assertRaises(ValueError):
                native.toast_identity(self.db)

    def test_wrapper_delivery_does_not_retry_ambiguous_dedicated_submission(self):
        spec=importlib.util.spec_from_file_location("identity_wrapper",ROOT/"bin/agent-notify.py")
        wrapper=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wrapper)
        self.config.write_text(json.dumps(configure.CONFIG),encoding="utf-8")
        with patch.object(wrapper,"DB",self.db), patch.object(native,"DB",self.db):
            a=argparse.Namespace(agent="fixture",cwd=str(self.root),notify=True,events=wrapper.DEFAULT_EVENTS)
            tid=wrapper.new_task(a,"native")
            with patch.object(wrapper.subprocess,"run",side_effect=subprocess.TimeoutExpired("helper",15)) as send:
                wrapper.event(tid,"process_succeeded",0)
                wrapper.event(tid,"process_succeeded",0)
                self.assertEqual(send.call_count,1)
                self.assertEqual(send.call_args.args[0][1:3],["--identity",configure.IDENTITY])
            with wrapper.connection() as db:
                self.assertEqual(db.execute("select delivery from events").fetchone()[0],"delivery-unknown")

    def test_plan_never_registers_or_writes(self):
        with patch.object(store, "verify_root", return_value=self.root), \
             patch.object(configure, "inspect", return_value={"registered": False, "configured": False}), \
             patch.object(configure, "register_new") as reg, patch.object(configure, "write_config") as write:
            self.assertEqual(configure.configure(self.root, "plan")["mode"], "plan")
            reg.assert_not_called()
            write.assert_not_called()

    def test_conflicting_registry_registration_refused(self):
        with patch.object(store, "active_release", return_value=self.root), \
             patch.object(configure, "registry_values", return_value={"DisplayName": ("Foreign", 1)}), \
             patch.object(configure.subprocess, "run") as probe:
            with self.assertRaises(store.StoreError):
                configure.inspect(self.root)
            probe.assert_not_called()

    def test_failed_registration_verification_does_not_select_sender(self):
        with patch.object(store,"verify_root",return_value=self.root), \
             patch.object(configure,"inspect",return_value={"registered":False,"configured":False}), \
             patch.object(configure,"register_new"), patch.object(configure,"registry_values",return_value=None), \
             patch.object(configure,"write_config") as write:
            with self.assertRaises(store.StoreError):
                configure.configure(self.root,"enable")
            write.assert_not_called()

    def test_existing_registration_with_foreign_activation_refused(self):
        values=configure.expected_values(self.root)
        values["CustomActivator"]=("{00000000-0000-0000-0000-000000000000}",1)
        with patch.object(store,"active_release",return_value=self.root), \
             patch.object(configure,"registry_values",return_value=values), \
             patch.object(configure.subprocess,"run") as probe:
            with self.assertRaises(store.StoreError):
                configure.inspect(self.root)
            probe.assert_not_called()

    def test_disable_keeps_history_and_rejects_foreign_config(self):
        self.config.write_text('{"identity":"Foreign"}', encoding="utf-8")
        with patch.object(store, "verify_root", return_value=self.root):
            with self.assertRaises(store.StoreError):
                configure.configure(self.root, "disable")
            self.assertTrue(self.config.exists())
            self.config.write_text(json.dumps(configure.CONFIG), encoding="utf-8")
            self.db.write_bytes(b"fixture-history")
            result = configure.configure(self.root, "disable")
            self.assertTrue(result["history_retained"])
            self.assertFalse(self.config.exists())
            self.assertEqual(self.db.read_bytes(), b"fixture-history")

    def test_config_write_does_not_overwrite(self):
        configure.write_config(self.root)
        before = self.config.read_bytes()
        with self.assertRaises(OSError):
            configure.write_config(self.root)
        self.assertEqual(before, self.config.read_bytes())

    def test_helper_xml_has_only_fixed_protocol_actions_and_escaped_text(self):
        helper = ROOT / "bin/agent-toast.exe"
        title = '<title><action arguments="cmd.exe" /></title>'
        body = '& " < > https://example.invalid/'
        p = subprocess.run([str(helper), "--preview", title, body],
                           capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr)
        root = ET.fromstring(p.stdout)
        self.assertEqual(root.attrib, {"activationType": "protocol", "launch": "ms-settings:notifications"})
        self.assertEqual([n.text for n in root.findall("./visual/binding/text")], [title, body])
        actions = root.findall("./actions/action")
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].attrib, {"content": "Notification settings",
                                            "arguments": "ms-settings:notifications",
                                            "activationType": "protocol"})


class SenderRetirementTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="notifier-retire-test-")
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        self.root=self.base/"runtime"
        (self.root/"notification-state").mkdir(parents=True)
        self.path=self.base/"receipt.json"
        self.pointer={"generation":3,"current":"0.7.0-rc.2","previous":"0.7.0-rc.1"}
        self.owned=configure.expected_values(self.root)
        self.values=dict(self.owned)
        for module,name,value in (
                (store,"verify_root",self.root),(store,"pointer",self.pointer),
                (store,"file_lock",nullcontext())):
            p=patch.object(module,name,return_value=value)
            p.start();self.addCleanup(p.stop)
        p=patch("plan_recovery_task.current_user_sid",return_value="S-1-5-21-100-200-300-1001")
        p.start();self.addCleanup(p.stop)
        p=patch.object(configure,"registry_values",side_effect=lambda:dict(self.values))
        p.start();self.addCleanup(p.stop)
        self.receipt=configure._retirement_receipt(self.root)
        self.digest=self.receipt["fingerprint"]

    def change(self,operation,digest=None,path=None,confirmed=True):
        return configure.change_retirement(self.root,operation,
            self.digest if digest is None else digest,
            self.path if path is None else path,confirmed)

    def replace(self,before,after):
        self.assertEqual(self.values,before)
        self.assertEqual(configure.store.read_json(self.path),self.receipt)
        self.values=dict(after)

    def test_read_only_retirement_plan(self):
        with patch.object(configure,"_replace_marker") as replace:
            report=configure.retirement_plan(self.root)
            replace.assert_not_called()
        self.assertTrue(report["can_retire"])
        self.assertFalse(report["changed"])
        self.assertEqual(report["fingerprint"],self.digest)
        self.assertFalse(self.path.exists())

    def test_retire_and_restore_preserve_registration_values(self):
        with patch.object(configure,"_replace_marker",side_effect=self.replace) as replace:
            result=self.change("retire")
            self.assertTrue(result["registration_retained"])
            self.assertEqual(self.values,configure.retired_values(self.digest))
            self.assertEqual({k:v for k,v in self.values.items() if k!="AgentNotifierRoot"},
                             {k:v for k,v in self.owned.items() if k!="AgentNotifierRoot"})
            self.assertTrue(configure.retirement_plan(self.root)["can_restore_from_receipt"])
            result=self.change("restore")
            self.assertEqual(result["mode"],"restored")
            self.assertFalse(result["configured"])
            self.assertEqual(self.values,self.owned)
            self.assertEqual(replace.call_count,2)
        self.assertEqual(store.read_json(self.path),self.receipt)

    def test_configured_sender_cannot_be_retired_or_restored(self):
        configure.config_path(self.root).write_text(json.dumps(configure.CONFIG))
        with patch.object(configure,"_replace_marker") as replace:
            self.assertFalse(configure.retirement_plan(self.root)["can_retire"])
            for operation in ("retire","restore"):
                with self.assertRaises(store.StoreError):self.change(operation)
            replace.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_foreign_registration_or_extra_values_refused(self):
        for values in ({"DisplayName":("Foreign",winreg.REG_SZ)},
                       {**self.owned,"Extra":(1,winreg.REG_DWORD)}):
            self.values=values
            with self.subTest(),patch.object(configure,"_replace_marker") as replace:
                self.assertFalse(configure.retirement_plan(self.root)["can_retire"])
                with self.assertRaises(store.StoreError):self.change("retire")
                replace.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_confirmation_generation_and_external_receipt_guards(self):
        with patch.object(configure,"_replace_marker") as replace:
            for options in ({"confirmed":False},{"digest":"0"*64},{"path":self.root/"receipt.json"}):
                with self.subTest(options=options),self.assertRaises(store.StoreError):self.change("retire",**options)
            self.pointer["generation"]=4
            with self.assertRaises(store.StoreError):self.change("retire")
            replace.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_existing_receipt_never_overwritten(self):
        self.path.write_text("keep")
        with patch.object(configure,"_replace_marker") as replace:
            with self.assertRaises(store.StoreError):self.change("retire")
            replace.assert_not_called()
        self.assertEqual(self.path.read_text(),"keep")

    def test_tampered_receipt_and_wrong_retired_marker_refused(self):
        with patch.object(configure,"_replace_marker",side_effect=self.replace):
            self.change("retire")
        self.path.write_text(json.dumps({**self.receipt,"generation":99}))
        with patch.object(configure,"_replace_marker") as replace:
            with self.assertRaises(store.StoreError):self.change("restore")
            self.path.write_text(json.dumps(self.receipt))
            self.values=configure.retired_values("0"*64)
            with self.assertRaises(store.StoreError):self.change("restore")
            replace.assert_not_called()

    def test_failed_transition_retains_receipt(self):
        with patch.object(configure,"_replace_marker",side_effect=OSError("fixture")) as replace:
            with self.assertRaises(OSError):self.change("retire")
            replace.assert_called_once()
        self.assertEqual(store.read_json(self.path),self.receipt)
        self.assertEqual(self.values,self.owned)

    def test_retired_classification_requires_exact_inventory(self):
        values=configure.retired_values(self.digest)
        self.assertEqual(configure.retired_fingerprint(values),self.digest)
        for invalid in ({**values,"Extra":(1,winreg.REG_DWORD)},
                        {**values,"AgentNotifierRoot":("retired:bad",winreg.REG_SZ)},
                        {**values,"ShowInSettings":(0,winreg.REG_DWORD)}):
            self.assertIsNone(configure.retired_fingerprint(invalid))
        self.assertIsNone(configure.retired_fingerprint(self.owned))


if __name__ == "__main__":
    unittest.main()
