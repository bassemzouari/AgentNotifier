"""Portable installer tests; no production files or external configuration."""
import json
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

    def test_manifest_refuses_extra_or_missing_inventory(self):
        metadata = s.read_json(self.source / p.MANIFEST)
        metadata["files"]["private.db"] = "0"*64
        s.atomic_json(self.source / p.MANIFEST, metadata)
        with self.assertRaises(s.StoreError):
            p.verify_bundle(self.source)


if __name__ == "__main__":
    unittest.main()
