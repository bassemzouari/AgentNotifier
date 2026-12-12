"""Crash-reconciliation qualification against isolated registries."""
import argparse
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

SCRIPT=Path(__file__).resolve().parents[1]/"bin/agent-notify.py"
sys.path.insert(0,str(SCRIPT.parent))
spec=importlib.util.spec_from_file_location("reconciliation_fixture",SCRIPT)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.state=self.root/"state"
        self.db=self.state/"tasks.sqlite3"
        self.env=dict(os.environ,AGENT_NOTIFIER_STATE_DIR=str(self.state),
                      AGENT_NOTIFY_MUTE="1",PYTHONDONTWRITEBYTECODE="1")
        self.opts=dict(env=self.env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE,text=True,encoding="utf-8",errors="replace",
                       creationflags=subprocess.CREATE_NO_WINDOW)
        for obj in (m,m.native):
            ctx=patch.object(obj,"DB",self.db);ctx.start();self.addCleanup(ctx.stop)
    def cli(self,*args,code=0):
        p=subprocess.run([sys.executable,"-B",str(SCRIPT),*args],timeout=20,**self.opts)
        self.assertEqual(p.returncode,code,p.stderr)
        return json.loads(p.stdout)
    def task(self,mode="acpx",child=True,verified=None):
        a=argparse.Namespace(agent="fixture",cwd=str(self.root),notify=False,events=m.DEFAULT_EVENTS)
        tid=m.new_task(a,mode,request_id=uuid.uuid4().hex if mode=="acpx-owned" else None,
                       queue_scope=("record","session") if mode=="acpx-queue" else None)
        with m.connection() as db:
            # Positive reused-PID evidence: same current PID, different valid
            # recorded creation token. The live test process is never killed.
            db.execute("UPDATE tasks SET worker_creation='1' WHERE id=?",(tid,))
            if child:
                db.execute("UPDATE tasks SET pid=?,creation='1',state='running' WHERE id=?",(os.getpid(),tid))
            if verified:
                db.execute("""UPDATE cooperative_turns SET phase='terminal',observed_outcome='provider_cancelled',
                    provider_outcome='provider_cancelled',wire_reason='cancelled',local_exit=130,
                    cleanup_verified=1,force_issued=0,control_verified=1,
                    graceful_requested=?,graceful_claimed=?,graceful_ack=? WHERE task_id=?""",
                    (m.utc(),m.utc(),m.utc(),tid))
        return tid
    def read_row(self,tid):
        with m.read_connection() as db:return dict(db.execute("SELECT * FROM tasks WHERE id=?",(tid,)).fetchone())
    def preview(self,tid,kind="monitor"):
        return self.cli("reconcile",kind,tid)
    def apply(self,tid,expected,kind="monitor",code=0):
        return self.cli("reconcile",kind,tid,"--apply","--expect",expected,code=code)
    def test_absent_database_preview_and_refusal_are_read_only(self):
        tid=uuid.uuid4().hex
        self.assertEqual(self.preview(tid)["decision"],"missing_database")
        self.assertFalse(self.state.exists())
        self.apply(tid,"0"*64,code=2)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.cli("native-interruption-plan")["total_active_records"],0)
        self.assertFalse(self.state.exists())
    def test_missing_legacy_tables_refuse_without_mutation(self):
        self.state.mkdir()
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("CREATE TABLE unrelated(id INTEGER)")
        before=self.db.read_bytes()
        for kind in ("monitor","native"):
            tid=uuid.uuid4().hex
            self.assertEqual(self.preview(tid,kind)["decision"],"missing_registry_evidence")
            self.apply(tid,"0"*64,kind,code=2)
        self.assertEqual(self.db.read_bytes(),before)

    def test_departed_unregistered_monitor_closes_without_launch_or_provider_claim(self):
        tid=self.task(child=False)
        before=self.db.read_bytes()
        plan=self.preview(tid)
        self.assertEqual(plan["decision"],"eligible")
        self.assertEqual(plan["child_identity"],"not_registered")
        self.assertEqual(plan["provider_outcome"],"unknown")
        self.assertEqual(self.db.read_bytes(),before)
        r=self.apply(tid,plan["review_hash"])
        self.assertTrue(r["changed"])
        self.assertFalse(r["notification_sent"])
        row=self.cli("status","--id",tid)[0]
        self.assertEqual(row["state"],"monitor_interrupted")
        self.assertIsNone(row["exit_code"])
        self.assertEqual(row["reconciliation"]["previous_state"],"starting")
        self.assertEqual(row["reconciliation"]["provider_outcome"],"unknown")
        self.assertEqual([(e["kind"],e["delivery"]) for e in row["events"]],
                         [("monitor_interrupted:reconciled","muted")])
        self.assertEqual(self.apply(tid,plan["review_hash"],code=2)["decision"],"settled")
    def test_stale_review_refused_without_schema_upgrade(self):
        tid=self.task()
        plan=self.preview(tid)
        with m.connection() as db:db.execute("UPDATE tasks SET enabled=1 WHERE id=?",(tid,))
        before=self.db.read_bytes()
        self.assertEqual(self.apply(tid,plan["review_hash"],code=2)["apply_decision"],"refused_or_stale")
        self.assertEqual(self.db.read_bytes(),before)
        self.assertIsNone(self.read_row(tid)["ended"])
    def test_worker_and_child_live_unknown_and_queue_are_refused(self):
        tid=self.task()
        for owner,child,decision in [("live","gone","owner_live"),("unknown","gone","owner_unknown"),
                                      ("gone","live","child_live"),("gone","unknown","child_unknown")]:
            with self.subTest(owner=owner,child=child),m.read_connection() as db, \
                 patch.object(m,"queue_worker_state",return_value=owner),patch.object(m,"observed_child_identity",return_value=child):
                self.assertEqual(m.monitor_reconciliation(db,tid)["decision"],decision)
        q=self.task("acpx-queue",child=False)
        self.assertEqual(self.preview(q)["decision"],"requires_specialized_recovery")
    def test_identity_rechecked_under_write_transaction(self):
        tid=self.task()
        plan=self.preview(tid)
        a=argparse.Namespace(kind="monitor",id=tid,apply=True,expect=plan["review_hash"])
        before=self.db.read_bytes()
        with patch.object(m,"queue_worker_state",side_effect=["gone","gone","live","gone"]),patch.object(m,"emit"):
            self.assertEqual(m.reconcile(a),2)
        self.assertEqual(self.db.read_bytes(),before)
        self.assertIsNone(self.read_row(tid)["ended"])
    def test_competing_reconciliation_applies_once(self):
        tid=self.task()
        plan=self.preview(tid)
        cmd=[sys.executable,"-B",str(SCRIPT),"reconcile","monitor",tid,"--apply","--expect",plan["review_hash"]]
        clients=[subprocess.Popen(cmd,**self.opts) for _ in range(2)]
        codes=[]
        for p in clients:
            out,err=p.communicate(timeout=20)
            codes.append(p.returncode)
        self.assertEqual(sorted(codes),[0,2])
        with m.read_connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM monitor_reconciliations").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0],1)
    def test_recover_verified_cooperative_evidence_not_just_observed_frame(self):
        tid=self.task("acpx-owned",verified=True)
        plan=self.preview(tid)
        self.assertEqual((plan["evidence"],plan["proposed_state"],plan["local_exit"],plan["provider_outcome"]),
                         ("verified_owner_receipt","cancelled",130,"provider_cancelled"))
        self.apply(tid,plan["review_hash"])
        row=self.cli("status","--id",tid)[0]
        self.assertEqual((row["state"],row["exit_code"]),("cancelled",130))
        self.assertEqual(row["cooperative_turn"]["control_verified"],1)
        other=self.task("acpx-owned",verified=True)
        with m.connection() as db:
            db.execute("UPDATE cooperative_turns SET provider_outcome=NULL,control_verified=0 WHERE task_id=?",(other,))
        plan=self.preview(other)
        self.assertEqual((plan["proposed_state"],plan["provider_outcome"]),("monitor_interrupted","unknown"))
        self.apply(other,plan["review_hash"])
        row=self.cli("status","--id",other)[0]
        self.assertIsNone(row["exit_code"])
        self.assertEqual(row["cooperative_turn"]["observed_outcome"],"provider_cancelled")
        self.assertIsNone(row["cooperative_turn"]["provider_outcome"])
    def test_conflicting_cooperative_evidence_refused(self):
        tid=self.task("acpx-owned",verified=True)
        with m.connection() as db:db.execute("UPDATE cooperative_turns SET wire_reason='end_turn' WHERE task_id=?",(tid,))
        self.assertEqual(self.preview(tid)["decision"],"conflicting_cooperative_evidence")
    def test_terminal_event_contradiction_refused(self):
        tid=self.task()
        with m.connection() as db:db.execute("INSERT INTO events VALUES(?, 'process_succeeded',?,'muted')",(tid,m.utc()))
        self.assertEqual(self.preview(tid)["decision"],"conflicting_terminal_evidence")
    def native_turn(self,agent="codex",terminal=True):
        x={"session_id":uuid.uuid4().hex,"cwd":str(self.root),"turn_id":"turn-one"}
        with patch.dict(os.environ,{"AGENT_NOTIFY_MUTE":"0","AGENT_NOTIFY_WRAPPED":"0"}),patch.object(m.native,"deliver"):
            m.native.handle(agent,"UserPromptSubmit",x)
            if terminal:m.native.handle(agent,"Stop",x)
        sid=m.native.digest(agent+":"+x["session_id"])
        with m.native.connection() as db:
            db.execute("UPDATE native_sessions SET active=1,next_mute=1 WHERE id=?",(sid,))
        return sid,x
    def test_native_repair_only_exact_recorded_terminal_and_preserve_preferences(self):
        sid,x=self.native_turn()
        plan=self.preview(sid,"native")
        self.assertEqual(plan["decision"],"eligible")
        self.assertEqual(plan["session_liveness"],"unknown")
        before=self.db.read_bytes()
        self.assertEqual(self.cli("native-interruption-plan")["sessions"][0],plan)
        self.assertEqual(self.db.read_bytes(),before)
        self.apply(sid,plan["review_hash"],"native")
        with m.read_connection() as db:
            row=db.execute("SELECT * FROM native_sessions WHERE id=?",(sid,)).fetchone()
            self.assertEqual((row["active"],row["sequence"],row["next_mute"]),(0,1,1))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM native_events").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM native_turn_ids").fetchone()[0],1)
        with patch.dict(os.environ,{"AGENT_NOTIFY_MUTE":"0","AGENT_NOTIFY_WRAPPED":"0"}),patch.object(m.native,"deliver") as deliver:
            m.native.handle("codex","Stop",x)
            m.native.handle("codex","UserPromptSubmit",dict(x,turn_id="turn-two"))
            m.native.handle("codex","Stop",x)
            self.assertFalse(deliver.called)
        self.assertEqual(self.preview(sid,"native")["decision"],"no_current_terminal_evidence")
        self.assertEqual(self.apply(sid,plan["review_hash"],"native",code=2)["apply_decision"],"refused_or_stale")
    def test_native_ambiguous_stale_or_unbound_refused(self):
        sid,_=self.native_turn("claude")
        self.assertEqual(self.preview(sid,"native")["decision"],"unbound_native_identity")
        sid,_=self.native_turn(terminal=False)
        self.assertEqual(self.preview(sid,"native")["decision"],"no_current_terminal_evidence")
        sid,_=self.native_turn()
        with m.connection() as db:db.execute("UPDATE native_sessions SET updated=? WHERE id=?",(m.utc(),sid))
        self.assertEqual(self.preview(sid,"native")["decision"],"conflicting_native_evidence")
        sid,_=self.native_turn()
        with m.connection() as db:
            db.execute("INSERT INTO native_turn_ids VALUES(?,?,1)",(sid,uuid.uuid4().hex))
        self.assertEqual(self.preview(sid,"native")["decision"],"ambiguous_native_identity")
    def test_retention_never_selects_reconciled_or_cooperative_records(self):
        tid=self.task();self.apply(tid,self.preview(tid)["review_hash"])
        c=self.task("acpx-owned",verified=True);self.apply(c,self.preview(c)["review_hash"])
        a=argparse.Namespace(agent="fixture",cwd=str(self.root),notify=False,events=m.DEFAULT_EVENTS)
        normal=m.new_task(a,"native");m.event(normal,"process_succeeded",0)
        with m.connection() as db:db.execute("UPDATE tasks SET ended='2000-01-01T00:00:00+00:00'")
        plan=self.cli("history-plan","--days","90")
        self.assertEqual((plan["eligible_tasks"],plan["eligible_events"]),(1,1))
        self.assertEqual(plan["excluded_reconciled_tasks"],2)
        self.assertEqual(plan["excluded_cooperative_tasks"],1)

    def test_actual_crashed_owned_supervisor_is_reconciled_without_exit_inference(self):
        p=subprocess.Popen([sys.executable,"-B",str(SCRIPT),"run-owned","--agent","fixture",
            "--cwd",str(self.root),"--mute","--","-c","import time;time.sleep(60)"],**self.opts)
        try:
            reg=json.loads(p.stderr.readline());tid=reg["task_id"]
            deadline=time.monotonic()+15
            row=None
            while p.poll() is None and time.monotonic()<deadline:
                row=self.read_row(tid)
                if row["pid"]:break
                time.sleep(.05)
            self.assertTrue(row and row["pid"])
            with m.Handle(row["pid"],query_image=False) as child:
                self.assertEqual(child.creation,row["creation"])
                self.assertTrue(child.running())
                self.assertEqual(self.preview(tid)["decision"],"owner_live")
                p.terminate()
                p.communicate(timeout=20)
                self.assertEqual(m.K.WaitForSingleObject(child.h,5000),0)
            plan=self.preview(tid)
            self.assertEqual((plan["worker_identity"],plan["child_identity"]),("gone","gone"))
            self.apply(tid,plan["review_hash"])
            self.assertIsNone(self.read_row(tid)["exit_code"])
        finally:
            if p.poll() is None:p.terminate()
            p.communicate(timeout=20)

if __name__=="__main__":
    unittest.main()
