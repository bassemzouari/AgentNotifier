"""Migration tests run only against disposable legacy-style installations."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "scripts"))
import migrate_legacy as migration
import runtime_manager as manager
import runtime_store as store
import configure_native as config


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agent-notifier-migration-")
        self.root = Path(self.temp.name) / "legacy with spaces"
        (self.root / "bin").mkdir(parents=True)
        (self.root / "notification-state").mkdir()
        self.db = self.root / "notification-state/tasks.sqlite3"
        self.original = {}
        for name, anchor in (
            ("agent-notify.py", 'DB = ROOT / "notification-state" / "tasks.sqlite3"'),
            ("agent_notify_native.py", 'DB=ROOT/"notification-state/tasks.sqlite3"'),
        ):
            code = f"""import os, json
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
{anchor}
print(json.dumps({{"db": str(DB), "legacy": True}}))
"""
            self.original[name] = code.encode()
            (self.root / "bin" / name).write_bytes(self.original[name])
        (self.root / "bin/agent-toast.exe").write_bytes(b"synthetic legacy helper")
        self.other = self.root / "bin/unrelated.py"
        self.other.write_bytes(b"unrelated")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("""
                CREATE TABLE tasks(id TEXT PRIMARY KEY, ended TEXT);
                CREATE TABLE native_sessions(id TEXT PRIMARY KEY, active INTEGER);
                CREATE TABLE preferences(name TEXT PRIMARY KEY, value TEXT);
                INSERT INTO tasks VALUES ('original-task','finished');
                INSERT INTO native_sessions VALUES ('original-session',0);
                INSERT INTO preferences VALUES ('mute','true');
            """)
        self.candidate = Path(self.temp.name) / "candidate"
        (self.candidate / "bin").mkdir(parents=True)
        for name in migration.ENTRYPOINTS:
            (self.candidate / "bin" / name).write_text(
                'import os,json\nfrom pathlib import Path\nprint(json.dumps({"db":str(Path(os.environ["AGENT_NOTIFIER_STATE_DIR"])/"tasks.sqlite3"),"legacy":False}))\n',
                encoding="utf-8")
        (self.candidate / "bin/agent-toast.exe").write_bytes(b"synthetic candidate helper")

    def tearDown(self):
        self.temp.cleanup()

    def prepare(self):
        return migration.prepare(self.root, "0.2.0-dev.3", self.candidate, release_format=1)

    def invoke(self, name="agent-notify.py"):
        child = subprocess.run([sys.executable, str(self.root / "bin" / name)],
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(child.returncode, 0, child.stderr)
        result = json.loads(child.stdout)
        self.assertTrue(Path(result["db"]).samefile(self.db))
        result["db"] = str(self.db)
        return result

    def assert_legacy(self):
        for name, data in self.original.items():
            self.assertEqual((self.root / "bin" / name).read_bytes(), data)

    def test_extended_candidate_adoption_and_rollback(self):
        bridge=self.candidate/"bin/agent_notify_acpx.mjs"
        bridge.write_bytes(b"export {};")
        version="0.8.2-rc.1"
        migration.prepare(self.root,version,self.candidate)
        prepared=self.root/migration.JOURNAL/"prepared"
        _,manifest=store.verify_release(prepared,version)
        self.assertEqual(manifest["format"],2)
        original=config.atomic_write
        def fail(path,*args,**kwargs):
            if path==self.root/"releases"/version/"manifest.json":
                raise OSError("fixture interruption after bridge copy")
            return original(path,*args,**kwargs)
        with patch.object(config,"atomic_write",side_effect=fail):
            with self.assertRaises(OSError):
                migration.apply(self.root,True)
        dest=self.root/"releases"/version/"bin/agent_notify_acpx.mjs"
        self.assertEqual(dest.read_bytes(),bridge.read_bytes())
        migration.recover(self.root,True)
        migration.apply(self.root,True)
        manager.activate(self.root,version,1)
        self.assertEqual(self.invoke()["legacy"],False)
        manager.rollback(self.root,2)
        self.assertEqual(self.invoke()["legacy"],True)
        self.assertEqual(dest.read_bytes(),bridge.read_bytes())

    def test_plan_and_prepare_do_not_replace_entrypoints(self):
        self.assertTrue(migration.plan(self.root)["ready"])
        self.assertFalse((self.root / migration.JOURNAL).exists())
        before = store.hash_file(self.db)
        self.prepare()
        self.assert_legacy()
        self.assertEqual(store.hash_file(self.db), before)
        self.assertEqual(self.other.read_bytes(), b"unrelated")
        snapshot = self.root / migration.JOURNAL / "tasks.before.sqlite3"
        with closing(sqlite3.connect(snapshot)) as db, db:
            self.assertEqual(db.execute("SELECT * FROM preferences").fetchall(), [("mute", "true")])
        self.assertFalse((self.root / store.MARKER).exists())

    def test_adopt_activate_and_rollback_preserve_state(self):
        self.prepare()
        self.assertTrue(migration.apply(self.root, True)["adopted"])
        for name in migration.ENTRYPOINTS:
            self.assertEqual(self.invoke(name), {"db": str(self.db), "legacy": True})
        self.assertEqual(manager.status(self.root)["current"], migration.LEGACY)
        self.assertFalse(migration.apply(self.root, True)["adopted"])
        manager.activate(self.root, "0.2.0-dev.3", 1)
        self.assertEqual(self.invoke(), {"db": str(self.db), "legacy": False})
        manager.rollback(self.root, 2)
        self.assertEqual(self.invoke(), {"db": str(self.db), "legacy": True})
        self.assertEqual(self.other.read_bytes(), b"unrelated")
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT id FROM tasks").fetchall(), [("original-task",)])
        for version in (migration.LEGACY, "0.2.0-dev.3"):
            self.assertFalse((self.root / "releases" / version / "notification-state").exists())
        with self.assertRaises(store.StoreError):
            migration.recover(self.root, True)

    def test_requires_quiescence_and_refuses_active_tasks(self):
        self.prepare()
        with self.assertRaises(store.StoreError):
            migration.apply(self.root)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE tasks SET ended=NULL")
        with self.assertRaises(store.StoreError):
            migration.apply(self.root, True)
        self.assert_legacy()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE tasks SET ended='finished'")
            db.execute("UPDATE native_sessions SET active=1")
        with self.assertRaises(store.StoreError):
            migration.apply(self.root, True)
        self.assert_legacy()

    def test_interrupted_cutover_recover_then_resume(self):
        self.prepare()
        real = config.atomic_write
        second = self.root / "bin/agent_notify_native.py"
        def fail(path, data, **kwargs):
            if path == second:
                raise OSError("synthetic cutover interruption")
            return real(path, data, **kwargs)
        with patch.object(config, "atomic_write", side_effect=fail):
            with self.assertRaises(OSError):
                migration.apply(self.root, True)
        self.assertNotEqual((self.root / "bin/agent-notify.py").read_bytes(),
                            self.original["agent-notify.py"])
        migration.recover(self.root, True)
        self.assert_legacy()
        self.assertTrue(migration.apply(self.root, True)["adopted"])
        self.assertEqual(self.invoke()["db"], str(self.db))

    def test_interrupted_cutover_resume_directly(self):
        self.prepare()
        real = config.atomic_write
        def fail(path, data, **kwargs):
            if path == self.root / store.MARKER:
                raise OSError("synthetic interruption")
            return real(path, data, **kwargs)
        with patch.object(config, "atomic_write", side_effect=fail):
            with self.assertRaises(OSError):
                migration.apply(self.root, True)
        self.assertTrue(migration.apply(self.root, True)["adopted"])

    def test_changed_entrypoint_refused(self):
        self.prepare()
        path = self.root / "bin/agent-notify.py"
        path.write_bytes(b"changed by another process")
        with self.assertRaises(store.StoreError):
            migration.apply(self.root, True)
        self.assertEqual(path.read_bytes(), b"changed by another process")

    def test_tampered_snapshot_refused(self):
        self.prepare()
        path = self.root / migration.JOURNAL / "tasks.before.sqlite3"
        path.write_bytes(b"corrupt")
        with self.assertRaises(store.StoreError):
            migration.apply(self.root, True)
        self.assert_legacy()

    def test_unknown_legacy_source_refused(self):
        (self.root / "bin/agent-notify.py").write_text("print('unknown')", encoding="utf-8")
        with self.assertRaises(store.StoreError):
            self.prepare()
        self.assertFalse((self.root / migration.JOURNAL).exists())

    def test_anchor_in_comment_or_string_is_not_a_declaration(self):
        name = "agent-notify.py"
        source = self.original[name].replace(
            b'DB = ROOT / "notification-state" / "tasks.sqlite3"',
            b'# DB = ROOT / "notification-state" / "tasks.sqlite3"\nDB = ROOT / "different.sqlite3"')
        (self.root / "bin" / name).write_bytes(source)
        with self.assertRaises(store.StoreError):
            self.prepare()

    def test_direct_adapted_legacy_ignores_inherited_state_override(self):
        self.prepare()
        migration.apply(self.root, True)
        target = self.root / "releases" / migration.LEGACY / "bin/agent-notify.py"
        for override in ("", str(Path(self.temp.name) / "wrong-state")):
            env = dict(os.environ, AGENT_NOTIFIER_STATE_DIR=override,
                       PYTHONDONTWRITEBYTECODE="1")
            child = subprocess.run([sys.executable, str(target)], env=env,
                                   capture_output=True, text=True, timeout=10)
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertTrue(Path(json.loads(child.stdout)["db"]).samefile(self.db))

    def test_observer_compatible_cutover_interleaves_both_entrypoints(self):
        self.prepare()
        real = config.atomic_write
        checkpoints = []
        def observe(path, data, **kwargs):
            result = real(path, data, **kwargs)
            if path in [self.root / "bin" / n for n in migration.ENTRYPOINTS]:
                for name in migration.ENTRYPOINTS:
                    self.assertEqual(self.invoke(name), {"db": str(self.db), "legacy": True})
                checkpoints.append(path.name)
            return result
        with patch.object(config, "atomic_write", side_effect=observe):
            migration.apply(self.root, keep_servers=True)
        self.assertEqual(checkpoints, list(migration.ENTRYPOINTS))
        self.assertEqual(manager.status(self.root)["current"], migration.LEGACY)

    def test_legacy_import_remains_pinned_after_candidate_activation(self):
        self.prepare()
        migration.apply(self.root, keep_servers=True)
        manager.activate(self.root, "0.2.0-dev.3", 1)
        child = subprocess.run([sys.executable, "-B", "-c",
                                "import sys; sys.path.insert(0, sys.argv[1]); import agent_notify_native",
                                str(self.root / "bin")], capture_output=True, text=True, timeout=10)
        self.assertEqual(child.returncode, 0, child.stderr)
        result = json.loads(child.stdout)
        self.assertTrue(Path(result["db"]).samefile(self.db))
        self.assertTrue(result["legacy"])

    def test_interrupted_observer_cutover_keeps_both_entrypoints_working(self):
        self.prepare()
        real = config.atomic_write
        def fail(path, data, **kwargs):
            if path == self.root / "bin/agent_notify_native.py":
                raise OSError("synthetic cutover interruption")
            return real(path, data, **kwargs)
        with patch.object(config, "atomic_write", side_effect=fail):
            with self.assertRaises(OSError):
                migration.apply(self.root, keep_servers=True)
        for name in migration.ENTRYPOINTS:
            self.assertTrue(self.invoke(name)["legacy"])
        with self.assertRaises(store.StoreError):
            manager.status(self.root)
        migration.apply(self.root, keep_servers=True)

    def test_observer_cutover_refuses_old_bootstrap(self):
        self.prepare()
        staged = self.root / migration.JOURNAL / "prepared"
        path = staged / "bin/agent-notify.py"
        path.write_bytes(path.read_bytes() + b"\n# simulated older bootstrap\n")
        marker = store.read_json(staged / store.MARKER)
        marker["bootstrap"][path.name] = store.hash_file(path)
        store.atomic_json(staged / store.MARKER, marker)
        with self.assertRaises(store.StoreError):
            migration.apply(self.root, keep_servers=True)
        self.assert_legacy()

    def test_existing_reserved_path_refused(self):
        (self.root / "releases").mkdir()
        self.assertFalse(migration.plan(self.root)["ready"])
        with self.assertRaises(store.StoreError):
            self.prepare()
        self.assert_legacy()

    def test_runtime_lock_blocks_adoption(self):
        self.prepare()
        with store.file_lock(self.root / "install.lock"):
            child = subprocess.run([sys.executable, str(SOURCE / "scripts/migrate_legacy.py"),
                                    "--root", str(self.root), "apply", "--quiescent"],
                                   capture_output=True, timeout=10)
            self.assertNotEqual(child.returncode, 0)
        self.assert_legacy()


if __name__ == "__main__":
    unittest.main()
