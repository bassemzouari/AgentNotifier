"""Real isolated cooperative bridge/registry tests and state machine checks."""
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
spec=importlib.util.spec_from_file_location("turn_registry_fixture",SCRIPT)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class CooperativeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.state=self.root/"state"
        self.env=dict(os.environ,AGENT_NOTIFIER_STATE_DIR=str(self.state),
                      AGENT_NOTIFY_MUTE="1",PYTHONDONTWRITEBYTECODE="1")
        self.opts=dict(env=self.env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE,text=True,encoding="utf-8",errors="replace",
                       creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(patch.stopall)
        self.db=self.state/"tasks.sqlite3"
    def call(self,*args):
        return subprocess.run([sys.executable,"-B",str(SCRIPT),*args],timeout=15,**self.opts)
    def row(self,tid):
        p=self.call("status","--id",tid)
        self.assertEqual(p.returncode,0,p.stderr)
        return json.loads(p.stdout)[0]
    def run_turn(self,text):
        try:
            package=Path(m.exe("acpx.cmd")).parent/"node_modules/acpx/package.json"
            m.exe("node.exe")
            metadata=json.loads(package.read_text(encoding="utf-8"))
            if metadata.get("version") not in ("0.23.0","0.24.0"):
                self.skipTest("Qualified local ACPX installation required")
        except (OSError,ValueError):
            self.skipTest("Qualified local ACPX installation required")
        file=self.root/"prompt.txt";file.write_text(text,encoding="utf-8")
        p=subprocess.Popen([sys.executable,"-B",str(SCRIPT),"run-cooperative","--agent","fixture",
            "--cwd",str(self.root),"--file",str(file),"--timeout","45","--mute"],**self.opts)
        def finish():
            if p.poll() is None:p.terminate()
            p.communicate(timeout=15)
        self.addCleanup(finish)
        line=p.stderr.readline()
        self.assertTrue(line,line)
        reg=json.loads(line)
        self.assertEqual(reg["event"],"registered")
        return p,reg["task_id"],reg["request_id"]
    def wait_phase(self,p,tid,phase):
        deadline=time.monotonic()+30
        while p.poll() is None and time.monotonic()<deadline:
            with closing(sqlite3.connect(self.db.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
                row=db.execute("SELECT phase FROM cooperative_turns WHERE task_id=?",(tid,)).fetchone()
            if row and row[0]==phase:return self.row(tid)
            time.sleep(.025)
        self.fail("requested phase not observed")
    def request(self,tid,rid,*args):
        p=self.call("cancel-turn",tid,"--request-id",rid,*args)
        return p.returncode,json.loads(p.stdout)
    def settle(self,p,tid):
        out,err=p.communicate(timeout=45)
        frames=[json.loads(line) for line in err.splitlines() if line.startswith("{")]
        self.assertTrue(frames,err)
        return p.returncode,frames[-1],self.row(tid)
    def test_exact_graceful_cancellation(self):
        p,tid,rid=self.run_turn("cooperative_slow")
        self.wait_phase(p,tid,"dispatched")
        code,wrong=self.request(tid,uuid.uuid4().hex,"--graceful")
        self.assertEqual((code,wrong["decision"]),(2,"wrong_request"))
        code,preview=self.request(tid,rid)
        self.assertEqual((code,preview["decision"]),(0,"eligible"))
        self.assertIsNone(self.row(tid)["cooperative_turn"]["graceful_requested"])
        code,force=self.request(tid,rid,"--force")
        self.assertEqual((code,force["decision"]),(2,"graceful_not_attempted"))
        requests=[subprocess.Popen([sys.executable,"-B",str(SCRIPT),"cancel-turn",tid,
                    "--request-id",rid,"--graceful"],**self.opts) for _ in range(2)]
        decisions=[]
        for request in requests:
            stdout,stderr=request.communicate(timeout=15)
            receipt=json.loads(stdout)
            self.assertFalse(receipt["termination_confirmed"])
            decisions.append(receipt["decision"])
        self.assertEqual(decisions.count("requested"),1)
        self.assertTrue(set(decisions)<={"requested","already_requested","settled","child_not_verified"})
        code,terminal,row=self.settle(p,tid)
        self.assertEqual((code,terminal["provider_outcome"],row["state"]),(130,"provider_cancelled","cancelled"))
        turn=row["cooperative_turn"]
        self.assertTrue(turn["graceful_requested"] and turn["graceful_claimed"] and turn["graceful_ack"])
        self.assertIsNone(turn["force_claimed"])
        self.assertEqual((turn["wire_reason"],turn["local_exit"],turn["cleanup_verified"]),("cancelled",130,1))
        self.assertEqual((turn["observed_outcome"],turn["provider_outcome"],turn["force_issued"],turn["control_verified"]),("provider_cancelled","provider_cancelled",0,1))
        self.assertEqual([e["kind"] for e in row["events"]],["cancelled"])
        self.assertEqual(self.request(tid,rid,"--graceful")[1]["decision"],"settled")
    def test_force_after_graceful_claim_keeps_provider_unknown(self):
        p,tid,rid=self.run_turn("cooperative_ignore")
        self.wait_phase(p,tid,"dispatched")
        self.assertEqual(self.request(tid,rid,"--graceful")[1]["decision"],"requested")
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            if self.row(tid)["cooperative_turn"]["graceful_ack"]:break
            time.sleep(.025)
        else:self.fail("graceful acknowledgement missing")
        self.assertEqual(self.request(tid,rid,"--force")[1]["decision"],"requested")
        code,terminal,row=self.settle(p,tid)
        self.assertEqual((code,row["state"],terminal["provider_outcome"]),(130,"cancelled","unknown"))
        self.assertTrue(terminal["force_termination_issued"] and terminal["tree_cleanup_verified"])
        self.assertTrue(row["cooperative_turn"]["force_claimed"])
        self.assertEqual(row["cooperative_turn"]["cleanup_verified"],1)
        self.assertEqual(row["cooperative_turn"]["force_issued"],1)
        self.assertIsNone(row["cooperative_turn"]["observed_outcome"])
        self.assertEqual(row["cooperative_turn"]["control_verified"],0)
    def test_natural_completion_and_no_implicit_force(self):
        p,tid,rid=self.run_turn("cooperative_ignore")
        self.wait_phase(p,tid,"dispatched")
        self.assertEqual(self.request(tid,rid,"--graceful")[1]["decision"],"requested")
        code,terminal,row=self.settle(p,tid)
        self.assertEqual((code,terminal["provider_outcome"],row["state"]),(0,"completed","process_succeeded"))
        self.assertFalse(terminal["force_termination_issued"])
        self.assertIsNone(row["cooperative_turn"]["force_requested"])
    def test_crashed_owner_no_replay_no_false_terminal(self):
        p,tid,rid=self.run_turn("cooperative_ignore")
        self.wait_phase(p,tid,"dispatched")
        p.terminate()
        p.communicate(timeout=15)
        row=self.row(tid)
        self.assertIsNone(row["ended"])
        self.assertIsNone(row["cooperative_turn"]["provider_outcome"])
        self.assertEqual(row["cooperative_turn"]["control_verified"],0)
        self.assertIsNone(row["cooperative_turn"]["force_issued"])
        self.assertEqual(self.request(tid,rid,"--graceful")[1]["decision"],"owner_not_verified")
        plan=self.call("interruption-plan")
        self.assertEqual(plan.returncode,0,plan.stderr)
        result=json.loads(plan.stdout)
        self.assertFalse(result["changed"])
        self.assertEqual(result["tasks"][0]["decision"],"interrupted_outcome_unknown")
        self.assertIsNone(self.row(tid)["ended"])
    def test_unknown_task_preview_does_not_create_database(self):
        code,result=self.request(uuid.uuid4().hex,uuid.uuid4().hex,"--graceful")
        self.assertEqual((code,result["decision"]),(2,"not_cooperative"))
        self.assertFalse(self.state.exists())
        plan=self.call("interruption-plan")
        self.assertEqual(json.loads(plan.stdout)["tasks"],[])
        self.assertFalse(self.state.exists())
    def test_claim_once_and_distinguish_observed_terminal_from_verified_result(self):
        import argparse
        with patch.object(m,"DB",self.db):
            a=argparse.Namespace(agent="fixture",cwd=str(self.root),notify=False,events=m.DEFAULT_EVENTS)
            rid=uuid.uuid4().hex
            tid=m.new_task(a,"acpx-owned",request_id=rid)
            with m.Handle(os.getpid(),query_image=False) as h:
                owner=(os.getpid(),h.creation,os.getpid(),h.creation)
            m.mark_running(tid,owner[2],owner[3])
            with m.connection() as db:
                db.execute("UPDATE cooperative_turns SET graceful_requested=? WHERE task_id=?",(m.utc(),tid))
            self.assertEqual(m.claim_turn_action(tid,rid,owner),"graceful")
            self.assertIsNone(m.claim_turn_action(tid,rid,owner))
            with self.assertRaises(ValueError):
                m.claim_turn_action(tid,rid,(*owner[:2],1,"wrong"))
            m.accept_turn_frame(tid,rid,owner,{"type":"admitted","requestId":rid})
            terminal={"type":"terminal","requestId":rid,"outcome":"cancelled_before_dispatch",
                "cancellationRequested":True,"providerCancellationConfirmed":False,"promptObserved":False,
                "toolEvents":0,"shutdown":"not_started","promptCount":0,"terminalWireCount":0,
                "terminalWireReason":None,"wireCancelCount":0}
            m.accept_turn_frame(tid,rid,owner,terminal)
            with m.read_connection() as db:
                row=m.cooperative_row(db,tid)
                self.assertEqual(row["observed_outcome"],"cancelled_before_dispatch")
                self.assertIsNone(row["provider_outcome"])
                self.assertEqual(row["control_verified"],0)
                self.assertIsNone(row["ended"])
            with self.assertRaises(ValueError):
                m.accept_turn_frame(tid,rid,owner,terminal)
            self.assertIsNone(m.claim_turn_action(tid,rid,owner))

    def test_preview_on_legacy_database_does_not_upgrade_schema(self):
        self.state.mkdir()
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY)")
        before=self.db.read_bytes()
        code,result=self.request(uuid.uuid4().hex,uuid.uuid4().hex,"--graceful")
        self.assertEqual((code,result["decision"]),(2,"not_cooperative"))
        self.assertEqual(self.db.read_bytes(),before)

    def test_terminal_validation_rejects_conflicting_evidence(self):
        frame={"type":"terminal","requestId":uuid.uuid4().hex,"outcome":"provider_cancelled",
            "cancellationRequested":True,"providerCancellationConfirmed":True,"promptObserved":True,
            "toolEvents":0,"shutdown":"completed","promptCount":1,"terminalWireCount":1,
            "terminalWireReason":"cancelled","wireCancelCount":1}
        self.assertEqual(m.terminal_evidence(frame),("provider_cancelled","cancelled"))
        for changes in ({"promptCount":2},{"terminalWireReason":"end_turn"},{"providerCancellationConfirmed":False}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                m.terminal_evidence({**frame,**changes})
        self.assertEqual(m.terminal_evidence({**frame,"toolEvents":1}),("unknown",None))

if __name__=="__main__":
    unittest.main()
