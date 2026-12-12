"""Deterministic tests for metadata-only exact-turn repair."""
import importlib.util
from pathlib import Path
import sqlite3
import queue
from unittest.mock import Mock
import tempfile
import unittest
from contextlib import closing

SOURCE=Path(__file__).with_name("codex_evidence.py")
spec=importlib.util.spec_from_file_location("codex_evidence",SOURCE)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class FakeClient:
    def __init__(self, threads, turns):
        self.threads=threads
        self.turns=turns
        self.calls=[]
    def pages(self,method,params,budget):
        self.calls.append((method,params,budget))
        if method=="thread/list":
            assert params["currentAccountOnly"] and params["useStateDbOnly"]
            yield self.threads.get(params["archived"],[])
        else:
            assert params["itemsView"]=="notLoaded"
            yield self.turns.get(params["threadId"],[])

def turn(raw="turn",status="failed",completed=100):
    return {"id":raw,"status":status,"startedAt":90,"completedAt":completed,
            "items":[],"itemsView":"notLoaded"}

class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name).resolve()/"tasks.sqlite3"
        self.sid=m.digest("codex:thread")
        self.token=m.digest("turn")
        with closing(sqlite3.connect(self.path)) as db,db:
            db.executescript("""CREATE TABLE native_sessions(id TEXT PRIMARY KEY,agent TEXT,project TEXT,
                sequence INTEGER,token TEXT,active INTEGER,started TEXT,updated TEXT,next_mute INTEGER);
                CREATE TABLE native_turn_ids(session TEXT,identity TEXT,sequence INTEGER,PRIMARY KEY(session,identity));
                CREATE TABLE native_events(session TEXT,turn TEXT,kind TEXT,observed TEXT,delivery TEXT,duration REAL,
                    PRIMARY KEY(session,turn,kind));""")
            db.execute("INSERT INTO native_sessions VALUES(?,'codex','fixture',1,?,1,'start','update',1)",(self.sid,self.token))
            db.execute("INSERT INTO native_turn_ids VALUES(?,?,1)",(self.sid,self.token))
    def snapshot(self):
        return m.snapshot_targets(self.path)
    def evidence(self,turns=None,threads=None):
        client=FakeClient(threads if threads is not None else {False:[{"id":"thread"}]},
                          {"thread":turns if turns is not None else [turn()]})
        return m.collect(client,self.snapshot())
    def preview(self):
        snapshot=self.snapshot()
        found=self.evidence()
        return m.assess(self.path,self.sid,snapshot[self.sid],found),found
    def test_shutdown_requires_only_eof_no_trailing_frames(self):
        for frames, valid in (([None],True),([],False),
                              ([{"id":99,"result":{}},None],False),
                              ([None,{"id":99,"result":{}}],False)):
            with self.subTest(frames=frames):
                c=m.CodexMetadata.__new__(m.CodexMetadata)
                c.process=Mock()
                c.process.wait.return_value=0
                c.reader_thread=Mock()
                c.reader_thread.is_alive.return_value=False
                c.reader_error=False
                c.frames=queue.Queue()
                for frame in frames:c.frames.put(frame)
                if valid:
                    c.__exit__(None,None,None)
                else:
                    with self.assertRaises(m.EvidenceError):
                        c.__exit__(None,None,None)

    def test_duplicate_rpc_keys_refused(self):
        with self.assertRaises(m.EvidenceError):
            m.unique_pairs([("id",1),("id",2)])

    def test_exact_identity_and_positive_terminal_required(self):
        for turns,decision in [([turn()],"exact_terminal_metadata"),
              ([turn("other")],"turn_not_found"),
              ([turn(status="inProgress")],"no_positive_terminal_metadata"),
              ([turn(completed=None)],"no_positive_terminal_metadata"),
              ([turn(completed=True)],"no_positive_terminal_metadata"),
              ([turn(completed=80)],"no_positive_terminal_metadata"),
              ([turn(),turn()],"ambiguous_turn")]:
            with self.subTest(decision=decision):
                self.assertEqual(self.evidence(turns)[self.sid][0],decision)
    def test_never_match_shared_session_tree_id(self):
        found=self.evidence(threads={False:[{"id":"other","sessionId":"thread"}]})
        self.assertEqual(found[self.sid][0],"thread_not_found")
    def test_archive_collision_refused(self):
        with self.assertRaises(m.EvidenceError):
            self.evidence(threads={False:[{"id":"thread"}],True:[{"id":"thread"}]})
    def test_unloaded_projection_required(self):
        with self.assertRaises(m.EvidenceError):
            self.evidence([{**turn(),"itemsView":"summary","items":[{"text":"private"}]}])
    def test_registry_mapping_must_be_unique(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("INSERT INTO native_turn_ids VALUES(?,?,1)",(self.sid,m.digest("other")))
        self.assertEqual(m.registry_decision(self.snapshot()[self.sid]),"ambiguous_registry_mapping")
        self.assertEqual(self.evidence(),{})
    def test_existing_terminal_is_not_overwritten(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("INSERT INTO native_events VALUES(?, '1','turn_completed','update','claimed',NULL)",(self.sid,))
        self.assertEqual(m.registry_decision(self.snapshot()[self.sid]),"existing_native_terminal")
    def test_apply_only_flag_and_separate_audit(self):
        before=self.path.read_bytes()
        plan,found=self.preview()
        self.assertEqual(self.path.read_bytes(),before)
        rows=m.apply_reviewed(self.path,{self.sid:plan["review_hash"]},found)
        self.assertTrue(rows[0]["changed"])
        with m.connection(self.path) as db:
            row=db.execute("SELECT * FROM native_sessions").fetchone()
            self.assertEqual((row["active"],row["sequence"],row["next_mute"],row["updated"]),(0,1,1,"update"))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM native_events").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM native_turn_ids").fetchone()[0],1)
            rec=db.execute("SELECT * FROM native_provider_reconciliations").fetchone()
            self.assertEqual((rec["terminal_status"],rec["completed_at"],rec["turn_identity"]),("failed",100,self.token))
        with self.assertRaises(m.EvidenceError):
            m.apply_reviewed(self.path,{self.sid:plan["review_hash"]},found)
    def test_changed_provider_evidence_refuses_entire_batch(self):
        plan,found=self.preview()
        before=self.path.read_bytes()
        changed={self.sid:("exact_terminal_metadata",{"status":"completed","started_at":90,"completed_at":100})}
        with self.assertRaises(m.EvidenceError):
            m.apply_reviewed(self.path,{self.sid:plan["review_hash"]},changed)
        self.assertEqual(self.path.read_bytes(),before)
    def test_newer_native_sequence_refuses_stale_review(self):
        plan,found=self.preview()
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE native_sessions SET sequence=2,token=?",(m.digest("new"),))
            db.execute("INSERT INTO native_turn_ids VALUES(?,?,2)",(self.sid,m.digest("new")))
        before=self.path.read_bytes()
        with self.assertRaises(m.EvidenceError):
            m.apply_reviewed(self.path,{self.sid:plan["review_hash"]},found)
        self.assertEqual(self.path.read_bytes(),before)
    def test_atomic_batch_refuses_missing_target(self):
        plan,found=self.preview()
        before=self.path.read_bytes()
        with self.assertRaises(m.EvidenceError):
            m.apply_reviewed(self.path,{self.sid:plan["review_hash"],"a"*32:"b"*64},found)
        self.assertEqual(self.path.read_bytes(),before)

if __name__=="__main__":
    unittest.main()
