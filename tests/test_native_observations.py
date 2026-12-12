"""Preserve native observation history without fabricating terminal events."""
from contextlib import redirect_stdout
import argparse
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"bin"))
import agent_notify_native as m

class NativeObservationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"tasks.sqlite3"
        for ctx in (patch.object(m,"DB",self.db),
                    patch.dict(os.environ,{"AGENT_NOTIFY_MUTE":"0","AGENT_NOTIFY_WRAPPED":"0"}),
                    patch.object(m,"deliver")):
            ctx.start()
            self.addCleanup(ctx.stop)

    def send(self,event,turn=None,agent="codex",**extra):
        payload={"session_id":"fixture","cwd":str(self.db.parent),**extra}
        if turn is not None:payload["turn_id"]=turn
        m.handle(agent,event,payload)

    def plan(self,limit=100):
        out=io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(m.observation_plan(argparse.Namespace(limit=limit)),0)
        return json.loads(out.getvalue())

    def test_absent_registry_read_only(self):
        self.assertEqual(self.plan()["current_count"],0)
        self.assertFalse(self.db.exists())

    def test_superseded_exact_old_turn_and_late_evidence(self):
        self.send("UserPromptSubmit","first")
        self.send("UserPromptSubmit","second")
        self.send("UserPromptSubmit","first")
        plan=self.plan()
        self.assertEqual(plan["active_flag_count"],1)
        self.assertEqual(plan["current"][0]["sequence"],2)
        self.assertEqual(plan["current"][0]["observation_state"],"awaiting_terminal_observation")
        self.assertEqual(plan["superseded_count"],1)
        old=plan["superseded"][0]
        self.assertEqual((old["sequence"],old["successor_sequence"],old["token"],old["observation_state"]),
                         (1,2,m.digest("first"),"superseded_without_terminal"))
        self.send("Stop","first")
        self.send("Stop","first")
        plan=self.plan()
        self.assertEqual(plan["current"][0]["active_flag"],1)
        self.assertEqual(plan["superseded"][0]["observation_state"],"late_terminal_observed")
        self.assertEqual(len(plan["superseded"][0]["late_terminal_evidence"]),1)
        self.assertFalse(m.deliver.called)
        self.send("Interrupt","first")
        self.assertEqual(self.plan()["superseded"][0]["observation_state"],"conflicting_terminal_evidence")
        self.assertFalse(m.deliver.called)
        self.send("Stop","second")
        self.assertEqual(self.plan()["current"][0]["observation_state"],"terminal_hook_observed")
        self.assertEqual(m.deliver.call_count,1)
        with m.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM native_events").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM scoped_observer_events").fetchone()[0],0)

    def test_unbound_superseded_observation_is_not_correlated(self):
        self.send("userPromptSubmitted",agent="copilot",timestamp=1)
        self.send("userPromptSubmitted",agent="copilot",timestamp=2)
        plan=self.plan()
        self.assertEqual(plan["superseded"][0]["observation_state"],"superseded_without_terminal")
        self.assertEqual(plan["superseded"][0]["agent"],"copilot")
        self.assertEqual(plan["active_flag_count"],1)

    def test_completed_turn_not_archived_and_replay_unchanged(self):
        self.send("UserPromptSubmit","first")
        self.send("Stop","first")
        self.send("UserPromptSubmit","second")
        self.send("Stop","first")
        self.assertEqual(self.plan()["superseded_count"],0)
        self.assertEqual(self.plan()["active_flag_count"],1)
        self.assertEqual(m.deliver.call_count,1)

    def test_existing_provider_audit_visible_without_schema_mutation(self):
        self.send("UserPromptSubmit","first")
        sid=m.digest("codex:fixture")
        with m.connection() as db:
            db.execute("""CREATE TABLE native_provider_reconciliations(
                session_id TEXT,sequence INTEGER,review_hash TEXT,reconciled TEXT,
                provider TEXT,provider_version TEXT,turn_identity TEXT,terminal_status TEXT,
                started_at INTEGER,completed_at INTEGER,PRIMARY KEY(session_id,sequence))""")
            db.execute("INSERT INTO native_provider_reconciliations VALUES(?,1,'review','stamp','codex','fixture',?,'failed',90,100)",(sid,m.digest("first")))
            db.execute("UPDATE native_sessions SET active=0 WHERE id=?",(sid,))
        before=self.db.read_bytes()
        plan=self.plan()
        self.assertEqual(self.db.read_bytes(),before)
        self.assertEqual(plan["current"][0]["observation_state"],"provider_terminal_reconciled")
        self.assertEqual(plan["current"][0]["provider_evidence"]["terminal_status"],"failed")
        self.send("UserPromptSubmit","second")
        self.assertEqual(self.plan()["current"][0]["observation_state"],"awaiting_terminal_observation")
        self.assertEqual(self.plan()["provider_repair_count"],1)
        self.assertEqual(self.plan()["provider_repairs"][0]["terminal_status"],"failed")

    def test_ambiguous_historical_mapping_refuses_late_terminal(self):
        self.send("UserPromptSubmit","first")
        self.send("UserPromptSubmit","second")
        sid=m.digest("codex:fixture")
        with m.connection() as db:
            db.execute("INSERT INTO native_turn_ids VALUES(?,?,1)",(sid,m.digest("ambiguous")))
        self.send("Stop","first")
        self.assertEqual(self.plan()["superseded"][0]["observation_state"],"superseded_without_terminal")
        self.assertFalse(m.deliver.called)

    def test_active_flag_with_terminal_event_is_conflict(self):
        self.send("UserPromptSubmit","first")
        self.send("Stop","first")
        with m.connection() as db:db.execute("UPDATE native_sessions SET active=1")
        self.assertEqual(self.plan()["current"][0]["observation_state"],"active_flag_conflicts_with_terminal_evidence")

    def test_incomplete_history_schema_refused_without_writes(self):
        self.send("UserPromptSubmit","first")
        with m.connection() as db:db.execute("DROP TABLE native_late_terminals")
        before=self.db.read_bytes()
        with self.assertRaises(ValueError):self.plan()
        self.assertEqual(self.db.read_bytes(),before)

    def test_inactive_without_evidence_not_reported_completed(self):
        self.send("UserPromptSubmit","first")
        with m.connection() as db:db.execute("UPDATE native_sessions SET active=0")
        self.assertEqual(self.plan()["current"][0]["observation_state"],"inactive_observation_unverified")

    def test_legacy_schema_read_only(self):
        self.send("UserPromptSubmit","first")
        with m.connection() as db:
            db.execute("DROP TABLE native_late_terminals")
            db.execute("DROP TABLE native_superseded_observations")
        before=self.db.read_bytes()
        self.assertEqual(self.plan()["active_flag_count"],1)
        self.assertEqual(self.db.read_bytes(),before)

    def test_bounded_report(self):
        for i in range(3):self.send("UserPromptSubmit",str(i))
        result=self.plan(1)
        self.assertEqual(result["superseded_count"],2)
        self.assertEqual(len(result["superseded"]),1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["session_liveness"],"not_established")

if __name__=="__main__":
    unittest.main()
