"""Isolated notification identity and fixed-action tests (no registry writes)."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
