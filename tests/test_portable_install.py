"""Portable installer tests; no production files or external configuration."""
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import portable_install as p
import runtime_manager as m
import runtime_store as s


class PortableTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.source = self.base / "bundle"
        self.source.mkdir()
        self.root = self.base / "install with spaces"
        for name in p.FILES:
            dest = self.source / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / name, dest)
        self.seal("0.6.0-dev.1")

    def tearDown(self):
        self.tmp.cleanup()

    def seal(self, version):
        s.atomic_json(self.source / p.MANIFEST, {
            "format": 2, "version": version, "commit": "a"*40,
            "platform": "windows-x64",
            "files": {name: s.hash_file(self.source / name) for name in p.FILES}})

    def install(self):
        with patch.object(p, "SOURCE", self.source), patch.object(m, "SOURCE", self.source):
            return p.install(self.root, self.source)

    def test_plan_read_only_and_actual_helper_preview(self):
        result = p.plan(self.root, self.source)
        self.assertEqual(result["operation"], "install")
        self.assertTrue(result["dependencies"]["helper_preview"])
        self.assertFalse(self.root.exists())

    def test_tampered_payload_refused_before_helper_execution(self):
        (self.source / "bin/agent-notify.py").write_text("tampered")
        with patch.object(p, "dependencies") as dep:
            with self.assertRaises(s.StoreError):
                p.plan(self.root, self.source)
            dep.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_foreign_directory_not_adopted(self):
        self.root.mkdir()
        marker = self.root / "foreign.txt"
        marker.write_text("keep")
        with self.assertRaises(OSError):
            self.install()
        self.assertEqual(list(self.root.iterdir()), [marker])

    def test_install_stage_activate_rollback_preserves_state(self):
        self.install()
        self.assertEqual(s.pointer(self.root)["current"], "0.6.0-dev.1")
        for name in p.LEGAL_FILES:
            self.assertEqual((self.root/"legal/0.6.0-dev.1"/name).read_bytes(), (self.source/name).read_bytes())
        launcher = self.root / "bin/agent-notify.py"
        proc = subprocess.run([sys.executable, str(launcher), "doctor"],
                              capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["sqlite"], "ok")
        db = self.root / "notification-state/tasks.sqlite3"
        before = db.read_bytes()
        self.seal("0.6.0-dev.2")
        result = p.stage(self.root, self.source)
        self.assertFalse(result["activated"])
        self.assertEqual(s.pointer(self.root)["current"], "0.6.0-dev.1")
        m.activate(self.root, "0.6.0-dev.2", 1)
        m.rollback(self.root, 2)
        self.assertEqual(s.pointer(self.root)["current"], "0.6.0-dev.1")
        self.assertEqual(db.read_bytes(), before)

    def test_legal_notices_retained_on_upgrade_and_rollback(self):
        self.install()
        self.seal("0.6.0-dev.2")
        p.stage(self.root, self.source)
        m.activate(self.root, "0.6.0-dev.2", 1)
        m.rollback(self.root, 2)
        for version in ("0.6.0-dev.1", "0.6.0-dev.2"):
            for name in p.LEGAL_FILES:
                self.assertEqual((self.root/"legal"/version/name).read_bytes(),
                                 (self.source/name).read_bytes())

    def test_conflicting_legal_notice_not_overwritten(self):
        self.install()
        notice=self.root/"legal/0.6.0-dev.1/NOTICE"
        notice.write_text("existing notice")
        with self.assertRaises(s.StoreError):
            p.stage(self.root,self.source)
        self.assertEqual(notice.read_text(),"existing notice")
        self.assertEqual(s.pointer(self.root)["generation"],1)

    def test_different_bootstrap_refused(self):
        self.install()
        (self.source / "scripts/runtime_dispatch.py").write_text("# different bootstrap")
        self.seal("0.6.0-dev.2")
        with self.assertRaises(s.StoreError):
            p.stage(self.root, self.source)
        self.assertEqual(s.pointer(self.root)["generation"], 1)

    def test_failed_stage_never_publishes_fresh_install(self):
        with patch.object(m, "stage", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                self.install()
        self.assertFalse(self.root.exists())
        self.assertFalse(list(self.base.glob(".agent-notifier-portable-*")))

    def test_modified_extracted_source_after_snapshot_cannot_enter_install(self):
        expected = s.hash_file(self.source / "bin/agent-notify.py")
        original = p.dependencies
        def mutate(snapshot):
            (self.source / "bin/agent-notify.py").write_text("changed after verification")
            return original(snapshot)
        with patch.object(p, "dependencies", side_effect=mutate):
            self.install()
        release = s.active_release(self.root)
        self.assertEqual(s.hash_file(release / "bin/agent-notify.py"), expected)

    def test_mutation_during_snapshot_copy_is_rejected(self):
        original = shutil.copyfile
        def mutate(source, dest, *args, **kwargs):
            result = original(source, dest, *args, **kwargs)
            if Path(source) == self.source / "bin/agent-notify.py":
                Path(dest).write_text("changed bytes")
            return result
        with patch.object(p.shutil, "copyfile", side_effect=mutate):
            with self.assertRaises(s.StoreError):
                p.plan(self.root, self.source)
        self.assertFalse(self.root.exists())

    def test_format3_install_validates_extended_payload(self):
        for name in set(p.BRIDGE_FILES)-set(p.FILES):
            dest=self.source/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(REPO/name,dest)
        s.atomic_json(self.source/p.MANIFEST,{
            "format":3,"version":"0.8.2-dev.3","commit":"a"*40,
            "platform":"windows-x64",
            "files":{name:s.hash_file(self.source/name) for name in p.BRIDGE_FILES}})
        self.install()
        release,manifest=s.verify_release(self.root,"0.8.2-dev.3")
        self.assertEqual(manifest["format"],2)
        self.assertEqual(set(manifest["files"]),set(s.BRIDGE_FILES))
        self.assertEqual((release/"bin/agent_notify_acpx.mjs").read_bytes(),
                         (REPO/"bin/agent_notify_acpx.mjs").read_bytes())
        q=subprocess.run([sys.executable,str(self.root/"bin/agent-notify.py"),"doctor"],
                         capture_output=True,text=True,timeout=20)
        self.assertEqual(q.returncode,0,q.stderr)

    def test_manifest_refuses_extra_or_missing_inventory(self):
        metadata = s.read_json(self.source / p.MANIFEST)
        metadata["files"]["private.db"] = "0"*64
        s.atomic_json(self.source / p.MANIFEST, metadata)
        with self.assertRaises(s.StoreError):
            p.verify_bundle(self.source)


class DecommissionTests(unittest.TestCase):
    setUp=PortableTests.setUp
    tearDown=PortableTests.tearDown
    seal=PortableTests.seal
    install=PortableTests.install

    def inventory(self):
        home=self.base/"home"
        home.mkdir(exist_ok=True)
        with patch.object(p,"_sender_inventory",return_value="absent"), \
             patch.object(p,"_scheduler_inventory",return_value="absent_or_unverifiable"):
            return p.decommission_plan(self.root,home)

    def test_fresh_install_plan_preserves_exact_files(self):
        self.install()
        before={str(f.relative_to(self.root)):f.read_bytes() for f in self.root.rglob("*") if f.is_file()}
        plan=self.inventory()
        self.assertEqual(plan["state"],{"status":"absent"})
        self.assertEqual(plan["known_native_configs"]["claude"],"absent")
        self.assertFalse(plan["changed"])
        self.assertFalse(plan["removal_authorized"])
        self.assertIn("scheduler_review_required",plan["findings"])
        self.assertEqual(before,{str(f.relative_to(self.root)):f.read_bytes() for f in self.root.rglob("*") if f.is_file()})

    def test_shared_root_refused_before_external_inspection(self):
        home=self.base/"home"
        home.mkdir()
        for root in (home,home/".agents",home/".agents"/"notifier",self.base,Path.home()/".agents"):
            with self.subTest(root=root),patch.object(p,"_hook_inventory") as hooks:
                with self.assertRaises(s.StoreError):p.decommission_plan(root,home)
                hooks.assert_not_called()

    def test_migrated_root_refused(self):
        self.install()
        (self.root/"notification-state/runtime-migration").mkdir()
        with self.assertRaises(s.StoreError):self.inventory()

    def test_missing_portable_legal_inventory_refused(self):
        self.install()
        (self.root/"legal/0.6.0-dev.1/LICENSE").unlink()
        with self.assertRaises(s.StoreError):self.inventory()

    def test_hook_reference_and_unsettled_state_are_reported_without_writes(self):
        self.install()
        home=self.base/"home";home.mkdir()
        config=home/".claude/settings.json";config.parent.mkdir()
        config.write_text(json.dumps({"hooks":{"example":[{"command":str(self.root/"bin/agent_notify_native.py")}]},"private":"PRIVATE_FIXTURE"}),encoding="utf-8")
        original=config.read_bytes()
        malformed=home/".codex/hooks.json";malformed.parent.mkdir()
        malformed.write_text("{",encoding="utf-8")
        db=self.root/"notification-state/tasks.sqlite3"
        with closing(sqlite3.connect(db)) as c, c:
            c.executescript("CREATE TABLE tasks(ended TEXT); INSERT INTO tasks VALUES(NULL); CREATE TABLE events(delivery TEXT); INSERT INTO events VALUES('claimed');")
        before=db.read_bytes()
        (self.root/"unrelated.txt").write_text("keep",encoding="utf-8")
        report=self.inventory()
        self.assertEqual(report["state"]["open_tasks"],1)
        self.assertEqual(report["state"]["claimed_task_events"],1)
        self.assertEqual(report["known_native_configs"]["claude"],"possible_reference")
        self.assertEqual(report["known_native_configs"]["codex"],"unverifiable")
        self.assertEqual(report["unexpected_root_entries"],1)
        for finding in ("unsettled_state","partial_state_schema","native_hook_review_required","unexpected_root_entries"):
            self.assertIn(finding,report["findings"])
        self.assertNotIn("PRIVATE_FIXTURE",json.dumps(report))
        self.assertEqual(config.read_bytes(),original)
        self.assertEqual(db.read_bytes(),before)

    def test_wal_database_not_opened(self):
        self.install()
        db=self.root/"notification-state/tasks.sqlite3"
        with closing(sqlite3.connect(db)) as c, c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("CREATE TABLE fixture(value TEXT)")
        before=db.read_bytes()
        with patch.object(p.sqlite3,"connect") as connect:
            plan=self.inventory()
            connect.assert_not_called()
        self.assertEqual(plan["state"]["status"],"unsupported_or_wal_journal_mode")
        self.assertEqual(db.read_bytes(),before)
        self.assertFalse(db.with_name(db.name+"-shm").exists())

    def test_scheduler_reference_is_conservative(self):
        from plan_recovery_task import NS
        from xml.etree.ElementTree import Element,SubElement,tostring
        task=Element("{"+NS+"}Task")
        actions=SubElement(task,"{"+NS+"}Actions")
        action=SubElement(actions,"{"+NS+"}Exec")
        SubElement(action,"{"+NS+"}Arguments").text=str(self.root/"bin/agent-notify.py")
        with patch.object(p.subprocess,"run",return_value=subprocess.CompletedProcess([],0,tostring(task),b"")):
            self.assertEqual(p._scheduler_inventory(self.root),"possible_reference")
        redirected=b'<?xml version="1.0" encoding="UTF-16"?>'+tostring(task)
        with patch.object(p.subprocess,"run",return_value=subprocess.CompletedProcess([],0,redirected,b"")):
            self.assertEqual(p._scheduler_inventory(self.root),"possible_reference")
        ambiguous=redirected.replace(b"Arguments>",b"Arguments>"+bytes([255]),1)
        with patch.object(p.subprocess,"run",return_value=subprocess.CompletedProcess([],0,ambiguous,b"")):
            self.assertEqual(p._scheduler_inventory(self.root),"unverifiable")
        with patch.object(p.subprocess,"run",return_value=subprocess.CompletedProcess([],1,b"",b"denied")):
            self.assertEqual(p._scheduler_inventory(self.root),"absent_or_unverifiable")


class ArchiveTests(unittest.TestCase):
    setUp=PortableTests.setUp
    seal=PortableTests.seal
    install=PortableTests.install

    def setUp(self):
        PortableTests.setUp(self)
        self.addCleanup(self.tmp.cleanup)
        for name,value in (("_hook_inventory",{"claude":"absent"}),
                           ("_sender_inventory","absent"),
                           ("_scheduler_inventory","no_literal_reference")):
            patcher=patch.object(p,name,return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.install()

    def snapshot(self,root):
        return {str(f.relative_to(root)):f.read_bytes()
                for f in root.rglob("*") if f.is_file()}

    def move(self,plan):
        return p.archive_installation(self.root,plan["generation"],plan["fingerprint"],True)

    def test_archive_and_restore_preserve_exact_bytes(self):
        # Initialize actual state and a muted synthetic completed task.
        launcher=self.root/"bin/agent-notify.py"
        r=subprocess.run([sys.executable,"-B",str(launcher),"run","--agent","fixture",
                          "--cwd",str(self.base),"--mute","--headless","--","-c","pass"],
                         capture_output=True,text=True,timeout=30)
        self.assertEqual(r.returncode,0,r.stderr)
        before=self.snapshot(self.root)
        plan=p.archive_plan(self.root)
        self.assertFalse(plan["changed"])
        self.assertEqual(self.snapshot(self.root),before)
        result=self.move(plan)
        archive=Path(result["archive"])
        self.assertFalse(self.root.exists())
        self.assertEqual(self.snapshot(archive),before)
        self.assertTrue(result["history_retained"])
        result=p.restore_installation(self.root,plan["generation"],plan["fingerprint"],True)
        self.assertEqual(result["mode"],"restored")
        self.assertFalse(archive.exists())
        self.assertEqual(self.snapshot(self.root),before)
        self.assertEqual(s.pointer(self.root)["generation"],plan["generation"])

    def test_confirmation_and_stale_generation_refused(self):
        plan=p.archive_plan(self.root)
        for generation,fingerprint,confirmed in (
                (1,plan["fingerprint"],False),
                (2,plan["fingerprint"],True),
                (1,"0"*64,True)):
            with self.subTest(generation=generation,confirmed=confirmed),self.assertRaises(s.StoreError):
                p.archive_installation(self.root,generation,fingerprint,confirmed)
        self.assertTrue(self.root.is_dir())

    def test_changed_file_after_plan_refused(self):
        plan=p.archive_plan(self.root)
        (self.root/"legal/0.6.0-dev.1/NOTICE").write_text("changed")
        with self.assertRaises(s.StoreError):self.move(plan)
        self.assertTrue(self.root.is_dir())

    def test_nested_foreign_file_refused(self):
        (self.root/"notification-state/foreign.txt").write_text("keep")
        with self.assertRaises(s.StoreError):p.archive_plan(self.root)

    def test_known_reference_or_unsettled_state_refused(self):
        with patch.object(p,"_hook_inventory",return_value={"claude":"possible_reference"}):
            with self.assertRaises(s.StoreError):p.archive_plan(self.root)
        with patch.object(p,"_sender_inventory",return_value="owned_registration"):
            with self.assertRaises(s.StoreError):p.archive_plan(self.root)
        with patch.object(p,"_scheduler_inventory",return_value="possible_reference"):
            with self.assertRaises(s.StoreError):p.archive_plan(self.root)
        with patch.object(p,"_state_inventory",return_value={"status":"read_only_snapshot","open_tasks":1}):
            with self.assertRaises(s.StoreError):p.archive_plan(self.root)

    def test_never_overwrite_archive_or_restoration_destination(self):
        plan=p.archive_plan(self.root)
        archive=Path(plan["archive"]);archive.mkdir()
        with self.assertRaises(s.StoreError):self.move(plan)
        archive.rmdir()
        self.move(plan)
        self.root.mkdir()
        (self.root/"foreign.txt").write_text("keep")
        with self.assertRaises(s.StoreError):
            p.restore_installation(self.root,plan["generation"],plan["fingerprint"],True)
        self.assertEqual((self.root/"foreign.txt").read_text(),"keep")
        self.assertTrue(archive.is_dir())

    def test_modified_archive_refused(self):
        plan=p.archive_plan(self.root)
        self.move(plan)
        archive=Path(plan["archive"])
        (archive/"legal/0.6.0-dev.1/NOTICE").write_text("changed")
        with self.assertRaises(s.StoreError):
            p.restore_installation(self.root,plan["generation"],plan["fingerprint"],True)
        self.assertFalse(self.root.exists())

    def test_failed_rename_leaves_source_intact(self):
        plan=p.archive_plan(self.root);before=self.snapshot(self.root)
        with patch.object(p.os,"rename",side_effect=PermissionError("busy")) as rename:
            with self.assertRaises(PermissionError):self.move(plan)
            rename.assert_called_once()
        self.assertEqual(self.snapshot(self.root),before)
        self.assertFalse(Path(plan["archive"]).exists())

    def test_hardlink_refused_without_touching_external_file(self):
        notice=self.root/"legal/0.6.0-dev.1/NOTICE"
        external=self.base/"external-notice"
        os.link(notice,external)
        original=external.read_bytes()
        with self.assertRaises(s.StoreError):p.archive_plan(self.root)
        self.assertEqual(external.read_bytes(),original)

    def test_ambiguous_external_evidence_requires_explicit_review(self):
        with patch.object(p,"_sender_inventory",return_value="other_or_conflicting_registration"), \
             patch.object(p,"_scheduler_inventory",return_value="absent_or_unverifiable"):
            report=p.archive_plan(self.root)
            self.assertIn("verify_other_or_conflicting_sender_is_unrelated",report["manual_reviews"])
            self.assertIn("verify_named_scheduler_task_absent_or_unrelated",report["manual_reviews"])
            self.assertFalse(report["changed"])
        with patch.object(p,"_scheduler_inventory",return_value="unverifiable"):
            with self.assertRaises(s.StoreError):p.archive_plan(self.root)

    def test_retired_sender_receipt_required_and_rechecked_before_archive(self):
        import configure_toast_identity as identity
        with patch("plan_recovery_task.current_user_sid", return_value="S-1-5-21-100-200-300-1001"):
            receipt = identity._retirement_receipt(self.root)
            path = self.base / "sender-receipt.json"
            s.atomic_json(path, receipt)
            values = identity.retired_values(receipt["fingerprint"])
            with patch.object(p, "_sender_inventory", return_value="retired_registration"), \
                 patch.object(identity, "registry_values", return_value=values) as registry:
                before = self.snapshot(self.root)
                with self.assertRaises(s.StoreError):
                    p.archive_plan(self.root)
                plan = p.archive_plan(self.root, path)
                self.assertEqual(plan["sender_fingerprint"], receipt["fingerprint"])
                self.assertEqual(self.snapshot(self.root), before)
                s.atomic_json(path, {**receipt, "generation": 99})
                with self.assertRaises(s.StoreError):
                    p.archive_installation(self.root, plan["generation"], plan["fingerprint"], True, path)
                s.atomic_json(path, receipt)
                registry.return_value = identity.retired_values("0"*64)
                with self.assertRaises(s.StoreError):
                    p.archive_installation(self.root, plan["generation"], plan["fingerprint"], True, path)
                self.assertEqual(self.snapshot(self.root), before)
                registry.return_value = values
                result = p.archive_installation(self.root, plan["generation"], plan["fingerprint"], True, path)
                archive = Path(result["archive"])
                self.assertEqual(self.snapshot(archive), before)
                p.restore_installation(self.root, plan["generation"], plan["fingerprint"], True)
                self.assertEqual(self.snapshot(self.root), before)
                self.assertEqual(s.read_json(path), receipt)
                self.assertEqual(registry.return_value, values)

    def test_sender_receipt_refused_when_sender_absent(self):
        path = self.base / "sender-receipt.json"
        s.atomic_json(path, {"fixture": True})
        with self.assertRaises(s.StoreError):
            p.archive_plan(self.root, path)

    def test_shared_root_refused_for_both_directions(self):
        for root in (Path.home(),Path.home()/".agents",Path.home()/".agents"/"child"):
            with self.subTest(root=root):
                with self.assertRaises(s.StoreError):p.archive_plan(root)
                with self.assertRaises(s.StoreError):p.restore_installation(root,1,"0"*64,True)


if __name__ == "__main__":
    unittest.main()
