"""Disposable mixed-inventory and interrupted-bootstrap tests."""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(REPO/"scripts"))
import runtime_manager as manager
import runtime_store as store
import migrate_bootstrap as migration


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name)
        self.root=self.base/"runtime"
        self.journal=self.base/"journal"
        self.source=self.base/"source"
        (self.source/"bin").mkdir(parents=True)
        for name in store.FILES[:2]:
            (self.source/"bin"/name).write_text("print('legacy fixture')\n",encoding="utf-8")
        (self.source/"bin"/"agent-toast.exe").write_bytes(b"fixture")
        (self.source/"bin"/"agent_notify_acpx.mjs").write_text("export {};\n",encoding="utf-8")
        manager.initialize(self.root)
        manager.stage(self.root,"0.8.2-dev.2",self.source,release_format=1)
        manager.activate(self.root,"0.8.2-dev.2",0)
        # Synthetic prior helper has the old format constraint. Actual pinned
        # predecessor bytes are exercised separately in real archive rehearsal.
        self.helper=self.root/"bin/_agent_runtime.py"
        self.marker=self.root/store.MARKER
        raw=self.helper.read_bytes().replace(b"if format_number == 2:",b"if False:")
        self.helper.write_bytes(raw)
        self.old=raw
        oldhash=hashlib.sha256(raw).hexdigest()
        self.patch=patch.object(migration,"OLD_HELPER",oldhash)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.marker.write_bytes(migration.marker_bytes(oldhash))
        self.oldmarker=self.marker.read_bytes()
        self.db=self.root/"notification-state/tasks.sqlite3"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY,ended TEXT);"
                "INSERT INTO tasks VALUES('existing','done');"
                "CREATE TABLE native_sessions(active INTEGER);"
                "INSERT INTO native_sessions VALUES(0);")
    def invoke(self,name="agent-notify.py",*args):
        return subprocess.run([sys.executable,"-B",str(self.root/"bin"/name),*args],
                              capture_output=True,text=True,timeout=10)
    def migrate(self):
        return migration.migrate(self.root,self.journal,1,True)
    def test_format_2_requires_migrated_bootstrap_and_mixed_rollback(self):
        with self.assertRaises(store.StoreError):
            manager.stage(self.root,"0.8.2-dev.3",self.source,release_format=2)
        self.assertFalse((self.root/"releases/0.8.2-dev.3").exists())
        before=self.db.read_bytes()
        plan=migration.plan(self.root,1)
        self.assertFalse(plan["changed"])
        self.assertFalse(self.journal.exists())
        self.assertEqual(self.invoke().stdout.strip(),"legacy fixture")
        r=self.migrate()
        self.assertEqual(r["generation"],1)
        self.assertEqual(self.db.read_bytes(),before)
        self.assertEqual(self.invoke().stdout.strip(),"legacy fixture")
        for name in store.FILES[:2]:
            (self.source/"bin"/name).write_text("print('extended fixture')\n",encoding="utf-8")
        manager.stage(self.root,"0.8.2-dev.3",self.source,release_format=2)
        _,manifest=store.verify_release(self.root,"0.8.2-dev.3")
        self.assertEqual(manifest["format"],2)
        self.assertEqual(set(manifest["files"]),set(store.BRIDGE_FILES))
        manager.activate(self.root,"0.8.2-dev.3",1)
        self.assertEqual(self.invoke().stdout.strip(),"extended fixture")
        manager.rollback(self.root,2)
        self.assertEqual(self.invoke().stdout.strip(),"legacy fixture")
        manager.activate(self.root,"0.8.2-dev.3",3)
        self.assertEqual(self.invoke().stdout.strip(),"extended fixture")
        self.assertEqual(self.db.read_bytes(),before)
    def interrupt(self):
        original=migration.config.atomic_write
        def fail(path,*args,**kwargs):
            if path==self.marker:
                raise OSError("fixture marker replacement interrupted")
            return original(path,*args,**kwargs)
        with patch.object(migration.config,"atomic_write",side_effect=fail):
            with self.assertRaises(OSError):
                self.migrate()
        self.assertTrue(self.journal.is_dir())
        self.assertNotEqual(self.helper.read_bytes(),self.old)
        self.assertEqual(self.marker.read_bytes(),self.oldmarker)
        self.assertNotEqual(self.invoke().returncode,0)
        hook=self.invoke("agent_notify_native.py","hook","claude","Stop")
        self.assertEqual(hook.returncode,0)
        self.assertEqual(json.loads(hook.stdout),{})
        self.assertEqual(store.pointer(self.root)["generation"],1)
    def test_interrupted_bootstrap_rejects_extended_staging(self):
        self.interrupt()
        with self.assertRaises(store.StoreError):
            manager.stage(self.root,"0.8.2-dev.4",self.source,release_format=2)
        self.assertFalse((self.root/"releases/0.8.2-dev.4").exists())
        self.assertFalse(list((self.root/"releases").glob(".stage-*")))
        migration.recover(self.root,self.journal,1,"old",True)

    def test_stage_revalidates_bootstrap_under_installer_lock(self):
        original=store.file_lock
        @contextmanager
        def interleaved(path):
            # Simulate another installer completing only the first bootstrap
            # replacement between the optimistic preflight and lock acquire.
            self.helper.write_bytes((REPO/"scripts/runtime_store.py").read_bytes())
            with original(path):
                yield
        with patch.object(store,"file_lock",side_effect=interleaved):
            with self.assertRaises(store.StoreError):
                manager.stage(self.root,"0.8.2-dev.4",self.source,release_format=2)
        self.assertFalse((self.root/"releases/0.8.2-dev.4").exists())
        self.assertFalse(list((self.root/"releases").glob(".stage-*")))
        self.assertEqual(self.marker.read_bytes(),self.oldmarker)

    def test_interrupted_migration_can_resume(self):
        self.interrupt()
        r=migration.recover(self.root,self.journal,1,"new",True)
        self.assertTrue(r["bootstrap_verified"])
        self.assertEqual(self.invoke().stdout.strip(),"legacy fixture")
        self.assertEqual(migration.recover(self.root,self.journal,1,"new",True),r)
    def test_interrupted_migration_can_restore_old_bootstrap(self):
        self.interrupt()
        migration.recover(self.root,self.journal,1,"old",True)
        self.assertEqual(self.helper.read_bytes(),self.old)
        self.assertEqual(self.marker.read_bytes(),self.oldmarker)
        self.assertEqual(self.invoke().stdout.strip(),"legacy fixture")
    def test_unexpected_partial_bytes_are_not_overwritten(self):
        self.interrupt()
        self.marker.write_bytes(b"foreign marker")
        current=self.helper.read_bytes()
        with self.assertRaises(store.StoreError):
            migration.recover(self.root,self.journal,1,"new",True)
        self.assertEqual(self.marker.read_bytes(),b"foreign marker")
        self.assertEqual(self.helper.read_bytes(),current)
    def test_preconditions_do_not_prepare_or_modify(self):
        for expected,confirmed in ((0,True),(1,False)):
            with self.subTest(expected=expected,confirmed=confirmed),self.assertRaises(store.StoreError):
                migration.migrate(self.root,self.journal,expected,confirmed)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO tasks VALUES('open',NULL)")
        with self.assertRaises(store.StoreError):
            self.migrate()
        self.assertFalse(self.journal.exists())
        self.assertEqual(self.helper.read_bytes(),self.old)
        self.assertEqual(self.marker.read_bytes(),self.oldmarker)
    def test_extended_payload_tampering_refused(self):
        self.migrate()
        manager.stage(self.root,"0.8.2-dev.3",self.source,release_format=2)
        payload=self.root/"releases/0.8.2-dev.3/bin/agent_notify_acpx.mjs"
        payload.write_text("changed")
        with self.assertRaises(store.StoreError):
            manager.activate(self.root,"0.8.2-dev.3",1)
        self.assertEqual(store.pointer(self.root)["current"],"0.8.2-dev.2")
    def test_old_bootstrap_restore_refused_after_extended_stage(self):
        self.migrate()
        manager.stage(self.root,"0.8.2-dev.3",self.source,release_format=2)
        current=self.helper.read_bytes()
        with self.assertRaises(store.StoreError):
            migration.recover(self.root,self.journal,1,"old",True)
        self.assertEqual(self.helper.read_bytes(),current)
        self.assertEqual(self.invoke().stdout.strip(),"legacy fixture")
    def test_recovery_refuses_tampered_journal(self):
        self.interrupt()
        (self.journal/"new-helper.py").write_text("changed")
        before=self.helper.read_bytes()
        with self.assertRaises(store.StoreError):
            migration.recover(self.root,self.journal,1,"new",True)
        self.assertEqual(self.helper.read_bytes(),before)
        self.assertEqual(self.marker.read_bytes(),self.oldmarker)

if __name__=="__main__":
    unittest.main()
