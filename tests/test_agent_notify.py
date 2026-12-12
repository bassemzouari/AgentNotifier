"""Local Windows acceptance suite. No AI calls, no new configuration."""
import argparse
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

SCRIPT=Path(__file__).resolve().parents[1]/"bin/agent-notify.py"
sys.path.insert(0,str(SCRIPT.parent))
spec=importlib.util.spec_from_file_location("agent_notify",SCRIPT)
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

# Subprocess fixtures and in-process tests use a fresh database, never a user's
# operational state. This also prevents test state leaking between CI runs.
def setUpModule():
    global _suite_tmp, _suite_env, _old_dbs
    _suite_tmp=tempfile.TemporaryDirectory(prefix="agent-notifier-tests-")
    _suite_env=patch.dict(os.environ,{"AGENT_NOTIFIER_STATE_DIR":_suite_tmp.name,
                                     "AGENT_NOTIFY_MUTE":"0","AGENT_NOTIFY_WRAPPED":"0"})
    _suite_env.start()
    _old_dbs=(m.DB,m.native.DB)
    m.DB=m.native.DB=Path(_suite_tmp.name)/"tasks.sqlite3"

def tearDownModule():
    m.DB,m.native.DB=_old_dbs
    _suite_env.stop()
    _suite_tmp.cleanup()

def command(*args):
    return [sys.executable,str(SCRIPT),*args]

def call(*args):
    p=subprocess.run(command(*args),capture_output=True,text=True,timeout=20)
    return p

def first_id(p):
    return json.loads(p.stderr.readline())["task_id"]

def status(tid):
    r=call("status","--id",tid)
    if r.returncode: raise RuntimeError("Status failed")
    return json.loads(r.stdout)[0]

def process(*args):
    return subprocess.Popen(command(*args),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                            text=True,stdin=subprocess.DEVNULL)

class UnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old=m.DB
        m.DB=Path(self.tmp.name)/"tasks.sqlite3"
    def tearDown(self):
        m.DB=self.old
        self.tmp.cleanup()
    def task(self,notify=True,events=m.DEFAULT_EVENTS):
        return m.new_task(argparse.Namespace(agent="fixture",cwd=self.tmp.name,notify=notify,events=events),"native")
    def attach_fixture(self):
        tid=self.task(False)
        m.mark_running(tid,12345,"child-token")
        with m.connection() as db:
            db.execute("UPDATE tasks SET worker_pid=?,worker_creation=? WHERE id=?",
                       (54321,"owner-token",tid))
        a=argparse.Namespace(pid=12345,agent="fixture",cwd=self.tmp.name,
                             notify=True,explicit_notify=True,events=m.DEFAULT_EVENTS)
        return tid,a,argparse.Namespace(creation="child-token")

    def task_row(self,tid):
        with m.connection() as db:
            return dict(db.execute("SELECT * FROM tasks WHERE id=?",(tid,)).fetchone())

    def test_attach_unknown_owner_refuses_without_mutation(self):
        tid,a,h=self.attach_fixture()
        before=self.task_row(tid)
        real_handle=m.Handle
        def inaccessible(pid,**kwargs):
            if pid==54321:
                raise OSError(5,"OpenProcess")
            return real_handle(pid,**kwargs)
        with patch.object(m,"Handle",side_effect=inaccessible):
            with self.assertRaises(m.AttachOwnerUnverified):
                m.register_attach(a,h)
        self.assertEqual(self.task_row(tid),before)

    def test_attach_proven_gone_owner_reuses_identity(self):
        tid,a,h=self.attach_fixture()
        with patch.object(m,"queue_worker_state",return_value="gone"):
            self.assertEqual(m.register_attach(a,h),(tid,True))
        row=self.task_row(tid)
        self.assertEqual(row["worker_pid"],os.getpid())
        self.assertEqual(row["mode"],"attach")
        self.assertEqual(row["enabled"],1)

    def test_attach_live_owner_does_not_transfer(self):
        tid,a,h=self.attach_fixture()
        with patch.object(m,"queue_worker_state",return_value="live"):
            self.assertEqual(m.register_attach(a,h),(tid,False))
        self.assertEqual(self.task_row(tid)["worker_pid"],54321)

    def test_status_distinguishes_inaccessible_owner_and_child(self):
        tid,_,_=self.attach_fixture()
        out=[]
        with patch.object(m,"queue_worker_state",side_effect=["unknown","unknown"]),patch.object(m,"emit",side_effect=out.append):
            m.status(argparse.Namespace(id=tid,active=True,monitored=False,limit=1))
        row=out[0][0]
        self.assertEqual(row["worker_identity_state"],"unknown")
        self.assertEqual(row["child_identity_state"],"unknown")
        self.assertIsNone(row["child_observed_running"])
        self.assertEqual(row["observed_state"],"monitor_identity_unknown")

    def test_attach_unowned_monitor_is_not_claimed(self):
        tid,a,h=self.attach_fixture()
        before=self.task_row(tid)
        with patch.object(m,"queue_worker_state",return_value="unowned"):
            with self.assertRaises(m.AttachOwnerUnverified):
                m.register_attach(a,h)
        self.assertEqual(self.task_row(tid),before)

    def test_status_known_and_unregistered_identities(self):
        tid,_,_=self.attach_fixture()
        for owner,child,expected,running in (
            ("live","live","running",True),
            ("gone","live","monitor_lost_child_running",True),
            ("gone","gone","monitor_lost_outcome_unknown",False),
            ("gone","unknown","monitor_lost_outcome_unknown",None),
        ):
            with self.subTest(owner=owner,child=child):
                out=[]
                with patch.object(m,"queue_worker_state",side_effect=[owner,child]),patch.object(m,"emit",side_effect=out.append):
                    m.status(argparse.Namespace(id=tid,active=True,monitored=False,limit=1))
                row=out[0][0]
                self.assertEqual(row["worker_identity_state"],owner)
                self.assertEqual(row["child_identity_state"],child)
                self.assertIs(row["child_observed_running"],running)
                self.assertEqual(row["observed_state"],expected)
        starting=self.task(False)
        out=[]
        with patch.object(m,"emit",side_effect=out.append):
            m.status(argparse.Namespace(id=starting,active=True,monitored=False,limit=1))
        self.assertEqual(out[0][0]["child_identity_state"],"not_registered")
        self.assertEqual(out[0][0]["observed_state"],"starting")

    def test_status_unowned_queue_preserves_queued_state(self):
        a=argparse.Namespace(agent="fixture",cwd=self.tmp.name,notify=False,events=m.DEFAULT_EVENTS)
        tid=m.new_task(a,"acpx-queue",("fixture-record","fixture-session"))
        m.queue_save_ack(tid,"fixture-record","fixture-request")
        out=[]
        with patch.object(m,"emit",side_effect=out.append):
            m.status(argparse.Namespace(id=tid,active=True,monitored=False,limit=1))
        row=out[0][0]
        self.assertEqual(row["worker_identity_state"],"unowned")
        self.assertEqual(row["child_identity_state"],"not_registered")
        self.assertEqual(row["observed_state"],"queued")

    def test_status_legacy_projection(self):
        tid,_,_=self.attach_fixture()
        out=[]
        with patch.object(m,"queue_worker_state",side_effect=["unknown","unknown"]),patch.object(m,"emit",side_effect=out.append):
            m.status(argparse.Namespace(id=tid,active=True,monitored=False,limit=1,status_schema=1))
        row=out[0][0]
        self.assertNotIn("worker_identity_state",row)
        self.assertNotIn("child_identity_state",row)
        self.assertIs(row["child_observed_running"],False)
        self.assertEqual(row["observed_state"],"monitor_lost_outcome_unknown")

    def test_attach_pid_reuse_requires_creation_token(self):
        tid,a,h=self.attach_fixture()
        with m.connection() as db:
            db.execute("UPDATE tasks SET worker_pid=?,worker_creation=? WHERE id=?",
                       (os.getpid(),"not-current-creation",tid))
        self.assertEqual(m.register_attach(a,h),(tid,True))
        with m.Handle(os.getpid()) as current:
            self.assertEqual(self.task_row(tid)["worker_creation"],current.creation)

    def test_attach_wait_interruption_keeps_execution_unsettled(self):
        for exc in (KeyboardInterrupt(), OSError(5,"fixture wait error")):
            with self.subTest(error=type(exc).__name__):
                child=subprocess.Popen([sys.executable,"-c","import sys;sys.stdin.read()"],
                                       stdin=subprocess.PIPE)
                try:
                    with m.Handle(child.pid) as h:
                        a=argparse.Namespace(pid=child.pid,creation=h.creation,
                            image=Path(h.image).name,agent="fixture",cwd=self.tmp.name,
                            notify=False,events=m.DEFAULT_EVENTS)
                    with patch.object(m.Handle,"wait",side_effect=exc),patch.object(m,"emit") as output:
                        code=m.attach(a)
                    self.assertEqual(code,130 if isinstance(exc,KeyboardInterrupt) else 1)
                    self.assertIsNone(child.poll())
                    tid=output.call_args_list[0].args[0]["task_id"]
                    self.assertIsNone(self.task_row(tid)["ended"])
                    rec=output.call_args_list[-1].args[0]
                    self.assertEqual(rec["state"],"monitor_interrupted")
                    self.assertTrue(rec["child_running"])
                    self.assertTrue(rec["recoverable_identity"])
                    self.assertFalse(rec["retry_automatically"])
                    row=self.task_row(rec["task_id"])
                    self.assertIsNone(row["ended"])
                    self.assertEqual(row["pid"],child.pid)
                    self.assertEqual(row["creation"],a.creation)
                    with m.connection() as db:
                        self.assertEqual(db.execute("SELECT kind FROM events WHERE task_id=?",
                            (row["id"],)).fetchone()[0],"monitor_interrupted:attach")
                        self.assertEqual(db.execute("SELECT stage FROM run_diagnostics WHERE task_id=?",
                            (row["id"],)).fetchone()[0],"attach_wait")
                finally:
                    child.stdin.close()
                    child.wait(timeout=10)

    def test_run_uses_retained_child_handle_not_pid_reopen(self):
        a=argparse.Namespace(agent="fixture",mode="native",cwd=self.tmp.name,notify=False,
            events=m.DEFAULT_EVENTS,headless=True,structured=False,turn_hooks=False,next_turn=False,
            forward_output=False,args=["--","-c","pass"])
        real=m.Handle
        def owner_only(pid,**kw):
            self.assertEqual(pid,os.getpid(),"launch must not reopen child PID")
            return real(pid,**kw)
        with patch.object(m,"Handle",side_effect=owner_only),patch.object(m,"emit") as output:
            self.assertEqual(m.run(a),0)
        row=self.task_row(output.call_args_list[-1].args[0]["task_id"])
        self.assertIsNotNone(row["pid"])
        self.assertTrue(row["creation"].isdigit())
        self.assertEqual(row["state"],"process_succeeded")

    def test_cancelled_zero_child_exit_returns_nonzero_wrapper(self):
        a=argparse.Namespace(agent="claude",mode="acpx",cwd=self.tmp.name,notify=False,
            events=m.DEFAULT_EVENTS,headless=True,structured=True,turn_hooks=False,next_turn=False,
            forward_output=False,args=["--","claude","exec"])
        frames=[{"jsonrpc":"2.0","id":7,"method":"session/prompt"},
                {"jsonrpc":"2.0","id":7,"result":{"stopReason":"cancelled"}}]
        script="print("+repr("\n".join(json.dumps(x) for x in frames))+")"
        with patch.object(m,"command",return_value=[sys.executable,"-c",script]),patch.object(m,"emit") as output:
            self.assertEqual(m.run(a),130)
        rec=output.call_args_list[-1].args[0]
        self.assertEqual((rec["exit_code"],rec["effective_exit_code"],rec["state"],rec["agent_outcome"]),
                         (0,130,"cancelled","cancelled"))
        row=self.task_row(rec["task_id"])
        self.assertEqual((row["state"],row["exit_code"]),("cancelled",0))

    def test_attach_event_failure_does_not_misreport_diagnostic(self):
        child=subprocess.Popen([sys.executable,"-c","import sys;sys.stdin.read()"],
                               stdin=subprocess.PIPE)
        try:
            with m.Handle(child.pid) as h:
                a=argparse.Namespace(pid=child.pid,creation=h.creation,
                    image=Path(h.image).name,agent="fixture",cwd=self.tmp.name,
                    notify=False,events=m.DEFAULT_EVENTS)
            with patch.object(m.Handle,"wait",side_effect=OSError(5,"fixture wait error")), \
                 patch.object(m,"event",side_effect=sqlite3.OperationalError("private detail")), \
                 patch.object(m,"emit") as output:
                self.assertEqual(m.attach(a),1)
            rec=output.call_args_list[-1].args[0]
            self.assertTrue(rec["interruption_event_unverified"])
            self.assertNotIn("diagnostic_persistence_failed",rec)
            self.assertNotIn("private detail",str(rec))
            self.assertIsNone(self.task_row(rec["task_id"])["ended"])
            with m.connection() as db:
                self.assertEqual(db.execute("SELECT stage FROM run_diagnostics WHERE task_id=?",
                    (rec["task_id"],)).fetchone()[0],"attach_wait")
        finally:
            child.stdin.close()
            child.wait(timeout=10)

    def test_retained_creation_token_survives_process_exit(self):
        child=subprocess.Popen([sys.executable,"-c","import sys;sys.stdin.read()"],
                               stdin=subprocess.PIPE)
        try:
            with m.Handle(child.pid) as h:
                expected=h.creation
            child.stdin.close()
            self.assertEqual(child.wait(timeout=10),0)
            self.assertEqual(m.process_creation(int(child._handle)),expected)
            self.assertEqual(child.poll(),0)
        finally:
            if child.poll() is None:
                child.stdin.close()
                child.wait(timeout=10)

    def test_attach_wait_unknown_liveness_is_not_terminal(self):
        child=subprocess.Popen([sys.executable,"-c","import sys;sys.stdin.read()"],
                               stdin=subprocess.PIPE)
        try:
            with m.Handle(child.pid) as h:
                a=argparse.Namespace(pid=child.pid,creation=h.creation,
                    image=Path(h.image).name,agent="fixture",cwd=self.tmp.name,
                    notify=False,events=m.DEFAULT_EVENTS)
            def interrupted(handle):
                # First liveness verification already passed; the follow-up
                # query fails and must not be interpreted as process exit.
                handle.running=lambda: (_ for _ in ()).throw(OSError(5,"fixture"))
                raise OSError(5,"fixture wait error")
            with patch.object(m.Handle,"wait",interrupted),patch.object(m,"emit") as output:
                self.assertEqual(m.attach(a),1)
            rec=output.call_args_list[-1].args[0]
            self.assertIsNone(rec["child_running"])
            self.assertFalse(rec["recoverable_identity"])
            self.assertIsNone(self.task_row(rec["task_id"])["ended"])
        finally:
            child.stdin.close()
            child.wait(timeout=10)

    def test_cancelled_nonzero_child_exit_retains_precedence(self):
        for code,state in ((1,"cancelled"),(3,"execution_timeout")):
            with self.subTest(code=code):
                a=argparse.Namespace(agent="claude",mode="acpx",cwd=self.tmp.name,notify=False,
                    events=m.DEFAULT_EVENTS,headless=True,structured=True,turn_hooks=False,next_turn=False,
                    forward_output=False,args=["--","claude","exec"])
                script="raise SystemExit("+str(code)+")"
                def cancelled(p,a,tid):
                    return p.wait(timeout=10),"cancelled",False
                with patch.object(m,"command",return_value=[sys.executable,"-c",script]),patch.object(m,"structured_result",side_effect=cancelled),patch.object(m,"emit") as output:
                    self.assertEqual(m.run(a),code)
                rec=output.call_args_list[-1].args[0]
                self.assertEqual((rec["exit_code"],rec["effective_exit_code"],rec["state"],rec["agent_outcome"]),
                                 (code,code,state,"cancelled"))

    def test_at_most_once(self):
        tid=self.task()
        with patch.object(m.subprocess,"run",return_value=subprocess.CompletedProcess([],0,"history-confirmed","")) as toast:
            m.event(tid,"process_succeeded",0)
            m.event(tid,"process_succeeded",0)
            self.assertEqual(toast.call_count,1)
        with m.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0],1)
    def test_muted_and_filter(self):
        with patch.object(m.subprocess,"run") as toast:
            m.event(self.task(False),"process_succeeded",0)
            m.event(self.task(True,"process_failed"),"process_succeeded",0)
            self.assertEqual(toast.call_count,0)
    def test_no_raw_output_storage(self):
        tid=self.task(False)
        with m.connection() as db:
            names=[r[1] for r in db.execute("PRAGMA table_info(tasks)")]
            self.assertFalse(set(names)&{"args","prompt","output","response","env","command"})
        m.event(tid,"process_failed",7)
    def test_event_classifier(self):
        self.assertEqual(m.classify("acpx",3),"execution_timeout")
        self.assertEqual(m.classify("native",3),"process_failed")
        self.assertEqual(m.classify("native",0),"process_succeeded")
    def test_duplicate_turn_and_next_only(self):
        tid=self.task(True,"turn_completed")
        with patch.object(m.subprocess,"run",return_value=subprocess.CompletedProcess([],0,"history-confirmed","")) as toast:
            m.event(tid,"turn_completed",final=False,key="turn_completed:1",disable_after=True)
            m.event(tid,"turn_completed",final=False,key="turn_completed:1",disable_after=True)
            m.event(tid,"turn_completed",final=False,key="turn_completed:2",disable_after=True)
            self.assertEqual(toast.call_count,1)
        with m.connection() as db:
            row=db.execute("SELECT enabled,ended FROM tasks WHERE id=?",(tid,)).fetchone()
            self.assertEqual(row["enabled"],0)
            self.assertIsNone(row["ended"])
    def test_structured_utf8_forwarding_on_ansi_pipe(self):
        import io
        raw=io.BytesIO()
        output=io.TextIOWrapper(raw,encoding="cp1252")
        line='{"text":"\\u6f22\\u5b57 \\U0001f600"}\\n'
        with patch.object(m.sys,"stdout",output):
            m.forward_structured_line(line)
        self.assertEqual(raw.getvalue(),line.encode("utf-8"))
        output.detach()

    def test_forward_failure_drains_and_records_terminal_turn(self):
        tid=self.task(False)
        class Fake:
            stdout=iter(['{"jsonrpc":"2.0","id":7,"method":"session/prompt"}',
                         '{"jsonrpc":"2.0","id":7,"result":{"stopReason":"end_turn"}}'])
            def wait(self): return 0
        with patch.object(m,"forward_structured_line",side_effect=BrokenPipeError(32,"private fixture detail")):
            result=m.structured_result(Fake(),argparse.Namespace(mode="acpx",agent="claude",forward_output=True),tid)
        self.assertEqual(result,(0,None,True))
        with m.connection() as db:
            row=dict(db.execute("SELECT * FROM run_diagnostics WHERE task_id=?",(tid,)).fetchone())
            self.assertEqual(row["stage"],"forward_output")
            self.assertEqual(row["error_type"],"BrokenPipeError")
            self.assertNotIn("private fixture detail",str(row))
            self.assertEqual(db.execute("SELECT kind FROM events WHERE task_id=?",(tid,)).fetchone()[0],"turn_completed")

    def test_redundant_json_format_is_normalized(self):
        for option in (["--format","json"],["--format=json"]):
            a=argparse.Namespace(agent="claude",structured=True,
                args=["--","--system-prompt","claude",*option,"--deny-all","claude","exec","--file","fixture.txt"])
            self.assertEqual(m.validated_acpx_args(a),
                ["--format","json","--system-prompt","claude","--deny-all","claude","exec","--file","fixture.txt"])

    def test_conflict_rejected_before_registration(self):
        a=argparse.Namespace(agent="claude",mode="acpx",cwd=self.tmp.name,notify=False,
            events=m.DEFAULT_EVENTS,headless=True,structured=True,turn_hooks=False,next_turn=False,
            args=["--","--format","text","claude","exec"])
        with self.assertRaises(m.InvocationError) as ctx:
            m.run(a)
        self.assertEqual(ctx.exception.code,"structured_format_conflict")
        with m.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],0)

    def test_launch_failure_stage_persisted_without_raw_error(self):
        a=argparse.Namespace(agent="claude",mode="acpx",cwd=self.tmp.name,notify=False,
            events=m.DEFAULT_EVENTS,headless=True,structured=True,turn_hooks=False,next_turn=False,
            args=["--","claude","exec"])
        with patch.object(m,"command",side_effect=FileNotFoundError(2,"private fixture detail")):
            self.assertEqual(m.run(a),1)
        with m.connection() as db:
            row=dict(db.execute("SELECT * FROM run_diagnostics").fetchone())
            task=db.execute("SELECT state,pid FROM tasks").fetchone()
            self.assertEqual(row["stage"],"resolve_command")
            self.assertEqual(row["errno"],2)
            self.assertEqual(task["state"],"infrastructure_failure")
            self.assertIsNone(task["pid"])
            self.assertNotIn("private fixture detail",str(row))

    def test_monitor_failure_retains_running_identity(self):
        a=argparse.Namespace(agent="claude",mode="acpx",cwd=self.tmp.name,notify=False,
            events=m.DEFAULT_EVENTS,headless=True,structured=True,turn_hooks=False,next_turn=False,
            forward_output=False,args=["--","claude","exec"])
        with patch.object(m,"command",return_value=[sys.executable,"-c","import time;time.sleep(3)"]), \
             patch.object(m,"structured_result",side_effect=OSError(5,"private detail")):
            self.assertEqual(m.run(a),1)
        with m.connection() as db:
            task=db.execute("SELECT id,pid,creation,ended FROM tasks").fetchone()
            diagnostic=db.execute("SELECT stage FROM run_diagnostics").fetchone()
        self.assertIsNone(task["ended"])
        self.assertEqual(diagnostic["stage"],"monitor")
        with m.Handle(task["pid"]) as child:
            self.assertEqual(child.creation,task["creation"])
            self.assertEqual(child.wait(),0)
        # A later terminal claim is not blocked by the earlier notice.
        self.assertTrue(m.event(task["id"],"monitor_interrupted"))
        with m.connection() as db:
            self.assertIsNotNone(db.execute("SELECT ended FROM tasks").fetchone()[0])

    @staticmethod
    def codex_stream(chunks=(), result=None, rpc_error=None, adapter=True):
        # Minimal synthetic fixture matching the observed ACP v1 envelope;
        # no personal response content, paths or real session identifiers.
        frames=[]
        if adapter:
            frames.append({"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":1}})
            frames.append({"jsonrpc":"2.0","id":0,"result":{"agentInfo":{
                "name":"@agentclientprotocol/codex-acp","version":"1.13.1"}}})
        frames.append({"jsonrpc":"2.0","id":7,"method":"session/prompt","params":{
            "sessionId":"fixture-session","prompt":[{"type":"text","text":"fixture"}]}})
        for session,text,tagged in chunks:
            update={"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":text}}
            if tagged:
                update.update({"messageId":"fixture-message","_meta":{"codex":{"phase":"final_answer"}}})
            frames.append({"jsonrpc":"2.0","method":"session/update","params":{
                "sessionId":session,"update":update}})
        if rpc_error is not None:
            frames.append({"jsonrpc":"2.0","id":7,"error":rpc_error})
        elif result is not None:
            frames.append({"jsonrpc":"2.0","id":7,"result":result})
        return [json.dumps(f) for f in frames]

    @staticmethod
    def provider_error_text():
        return json.dumps({"type":"error","status":400,"error":{
            "type":"invalid_request_error","message":"Synthetic unavailable model",
            "code":"model_not_found","subreason":"model_not_in_accessible_catalog"}})+"\n\n"

    def replay_codex(self,frames,expected_event=None):
        tid=self.task(False)
        class Fake:
            stdout=iter(frames)
            def wait(self): return 0
        result=m.structured_result(Fake(),argparse.Namespace(
            mode="acpx",agent="codex",forward_output=False),tid)
        with m.connection() as db:
            events=[r["kind"] for r in db.execute("SELECT kind FROM events WHERE task_id=?",(tid,))]
        self.assertEqual(events,[expected_event] if expected_event else [])
        return result

    def test_codex_legacy_provider_error_is_failure_not_completion(self):
        chunks=[("fixture-session","Warning: missing model metadata",False),
                ("fixture-session",self.provider_error_text(),False)]
        result={"stopReason":"end_turn","usage":None,"_meta":{"quota":{"model_usage":[]}}}
        self.assertEqual(self.replay_codex(self.codex_stream(chunks,result),"turn_failed"),
                         (0,"agent_failed",False))

    def test_codex_success_and_tagged_json_are_not_provider_failure(self):
        for text in ("EXPECTED_MARKER",self.provider_error_text()):
            with self.subTest(text=text):
                chunks=[("fixture-session",text,True)]
                self.assertEqual(self.replay_codex(self.codex_stream(chunks,{"stopReason":"end_turn"}),
                                                   "turn_completed"),(0,None,False))

    def test_codex_unrelated_error_not_attributed_to_current_prompt(self):
        chunks=[("other-session",self.provider_error_text(),False),
                ("fixture-session","EXPECTED_MARKER",True)]
        self.assertEqual(self.replay_codex(self.codex_stream(chunks,{"stopReason":"end_turn"}),
                                           "turn_completed"),(0,None,False))

    def test_codex_conflicting_model_output_is_not_proof_of_recovery(self):
        tagged=("fixture-session","EXPECTED_MARKER",True)
        error=("fixture-session",self.provider_error_text(),False)
        for chunks in ([error,tagged],[tagged,error],[tagged,error,tagged]):
            with self.subTest(chunks=chunks):
                self.assertEqual(self.replay_codex(self.codex_stream(chunks,{"stopReason":"end_turn"}),
                                                   "turn_stopped"),(0,"agent_outcome_unknown",False))
        self.assertEqual(self.replay_codex(self.codex_stream([error],{
            "stopReason":"end_turn","usage":{"outputTokens":12}}),"turn_stopped"),
                         (0,"agent_outcome_unknown",False))

    def test_codex_plain_untagged_diagnostic_without_inference_is_unknown(self):
        chunks=[("fixture-session","Synthetic service failure",False)]
        self.assertEqual(self.replay_codex(self.codex_stream(chunks,{"stopReason":"end_turn","usage":None}),
                                           "turn_stopped"),(0,"agent_outcome_unknown",False))

    def test_codex_positive_usage_and_nonterminal_warning_are_not_failure(self):
        chunks=[("fixture-session","Synthetic warning",False)]
        self.assertEqual(self.replay_codex(self.codex_stream(chunks,{
            "stopReason":"end_turn","usage":{"outputTokens":12},
            "_meta":{"jetbrains":{"air":{"sessionFailure":{"severity":"warning"}}}}}),
            "turn_completed"),(0,None,False))

    def test_codex_terminal_failure_metadata_and_rpc_error(self):
        result={"stopReason":"end_turn","_meta":{"jetbrains":{"air":{
            "sessionFailure":{"severity":"error"}}}}}
        self.assertEqual(self.replay_codex(self.codex_stream(result=result),"turn_failed"),
                         (0,"agent_failed",False))
        self.assertEqual(self.replay_codex(self.codex_stream(rpc_error={
            "code":-32603,"message":"Synthetic error"}),"turn_failed"),(0,"agent_failed",False))

    def test_missing_prompt_terminal_result_is_unknown(self):
        self.assertEqual(self.replay_codex(self.codex_stream(),"turn_stopped"),(0,"agent_outcome_unknown",False))

    def test_malformed_terminal_responses_are_unverified(self):
        for fields in ({},{"result":None},{"result":{}},{"result":{"stopReason":"future"}},
                       {"error":None},{"error":{"code":-1}},{"error":{"code":True,"message":"x"}},
                       {"result":{"stopReason":"end_turn"},"error":{"code":-1,"message":"x"}}):
            with self.subTest(fields=fields):
                frames=self.codex_stream()
                frames.append(json.dumps({"jsonrpc":"2.0","id":7,**fields}))
                self.assertEqual(self.replay_codex(frames,"turn_stopped"),(0,"agent_outcome_unknown",False))

    def test_malformed_frame_does_not_consume_valid_terminal_response(self):
        frames=self.codex_stream([("fixture-session","OK",True)],{"stopReason":"end_turn"})
        frames.insert(-1,json.dumps({"jsonrpc":"2.0","id":7,"result":None}))
        self.assertEqual(self.replay_codex(frames,"turn_completed"),(0,None,False))

    def test_opposite_direction_rpc_id_collision_is_unverified(self):
        for reverse in (False,True):
            frames=self.codex_stream([("fixture-session","OK",True)])
            frames.append(json.dumps({"jsonrpc":"2.0","id":7,"method":"session/request_permission"}))
            responses=[{"jsonrpc":"2.0","id":7,"result":{"outcome":{"outcome":"selected"}}},
                       {"jsonrpc":"2.0","id":7,"error":{"code":-32603,"message":"x"}}]
            if reverse:
                responses.reverse()
            frames.extend(json.dumps(x) for x in responses)
            self.assertEqual(self.replay_codex(frames,"turn_stopped"),(0,"agent_outcome_unknown",False))

    def test_codex_missing_or_unrelated_initialize_and_missing_session(self):
        error=("fixture-session",self.provider_error_text(),False)
        frames=self.codex_stream([error],{"stopReason":"end_turn"},adapter=False)
        self.assertEqual(self.replay_codex(frames,"turn_stopped"),(0,"agent_outcome_unknown",False))
        unrelated=json.dumps({"jsonrpc":"2.0","id":99,"result":{
            "agentInfo":{"name":"@agentclientprotocol/codex-acp"}}})
        self.assertEqual(self.replay_codex([unrelated,*frames],"turn_stopped"),(0,"agent_outcome_unknown",False))
        frames=self.codex_stream([error],{"stopReason":"end_turn"})
        request=json.loads(frames[2])
        del request["params"]["sessionId"]
        frames[2]=json.dumps(request)
        self.assertEqual(self.replay_codex(frames,"turn_stopped"),(0,"agent_outcome_unknown",False))

    def test_split_error_and_commentary_are_not_final_model_evidence(self):
        error=self.provider_error_text()
        frames=self.codex_stream([("fixture-session",error[:50],False),
                                  ("fixture-session",error[50:],False)],
                                 {"stopReason":"end_turn"})
        self.assertEqual(self.replay_codex(frames,"turn_stopped"),(0,"agent_outcome_unknown",False))
        frames=self.codex_stream([("fixture-session","thinking",True)],{"stopReason":"end_turn"})
        frame=json.loads(frames[-2])
        frame["params"]["update"]["_meta"]["codex"]["phase"]="commentary"
        frames[-2]=json.dumps(frame)
        self.assertEqual(self.replay_codex(frames,"turn_stopped"),(0,"agent_outcome_unknown",False))

    def test_known_stop_reasons_retain_compatibility(self):
        for reason in ("cancelled","max_tokens","max_turn_requests","refusal"):
            with self.subTest(reason=reason):
                self.assertEqual(self.replay_codex(self.codex_stream(result={"stopReason":reason}),
                                                   "turn_stopped"),
                                 (0,"cancelled" if reason=="cancelled" else None,False))

    def test_multi_prompt_failure_not_overwritten_by_later_success(self):
        first=self.codex_stream([("fixture-session",self.provider_error_text(),False)],{"stopReason":"end_turn"})
        second=self.codex_stream([("fixture-session","OK",True)],{"stopReason":"end_turn"},adapter=False)
        tid=self.task(False)
        class Fake:
            stdout=iter([*first,*second])
            def wait(self): return 0
        self.assertEqual(m.structured_result(Fake(),argparse.Namespace(
            mode="acpx",agent="codex",forward_output=False),tid),(0,"agent_failed",False))
        with m.connection() as db:
            events=[r["kind"] for r in db.execute("SELECT kind FROM events WHERE task_id=?",(tid,))]
        self.assertCountEqual(events,["turn_failed","turn_completed"])

    def test_native_structured_turn_failed_with_zero_child_exit(self):
        tid=self.task(False)
        class Fake:
            stdout=iter(['{"type":"turn.failed","error":{"message":"x"}}'])
            def wait(self): return 0
        self.assertEqual(m.structured_result(Fake(),argparse.Namespace(
            mode="native",agent="codex",forward_output=False),tid),(0,"agent_failed",False))

    def test_structured_failure_exit_state_and_subscription_compatibility(self):
        frames=self.codex_stream([("fixture-session",self.provider_error_text(),False)],
                                 {"stopReason":"end_turn","usage":None})
        for code,state in ((0,"agent_failed"),(1,"process_failed"),(3,"execution_timeout")):
            with self.subTest(code=code):
                a=argparse.Namespace(agent="codex",mode="acpx",cwd=self.tmp.name,notify=False,
                    events="process_failed,execution_timeout,agent_failed",headless=True,structured=True,
                    turn_hooks=False,next_turn=False,forward_output=False,args=["--","codex","exec"])
                script="print("+repr("\n".join(frames))+");raise SystemExit("+str(code)+")"
                with patch.object(m,"command",return_value=[sys.executable,"-c",script]), \
                     patch.object(m,"emit") as emit:
                    self.assertEqual(m.run(a),code or 1)
                receipt=emit.call_args_list[-1].args[0]
                self.assertEqual(receipt["exit_code"],code)
                self.assertEqual(receipt["effective_exit_code"],code or 1)
                self.assertEqual(receipt["state"],state)
                self.assertEqual(receipt["agent_outcome"],"agent_failed")
                with m.connection() as db:
                    row=db.execute("SELECT state,exit_code FROM tasks WHERE id=?",(receipt["task_id"],)).fetchone()
                    kinds=[r["kind"] for r in db.execute("SELECT kind FROM events WHERE task_id=?",(receipt["task_id"],))]
                self.assertEqual(tuple(row),(state,code))
                self.assertCountEqual(kinds,["turn_failed",state])

    def test_structured_acpx_cancelled(self):
        tid=self.task(False)
        class Fake:
            stdout=iter(['{"jsonrpc":"2.0","id":7,"method":"session/prompt"}',
                         '{"jsonrpc":"2.0","id":7,"result":{"stopReason":"cancelled"}}'])
            def wait(self): return 0
        result=m.structured_result(Fake(),argparse.Namespace(mode="acpx",agent="claude",forward_output=False),tid)
        self.assertEqual(result,(0,"cancelled",False))

class IntegrationTests(unittest.TestCase):
    def test_concurrent_muted_and_disarm(self):
        with tempfile.TemporaryDirectory() as d:
            a=process("run","--agent","fixture","--cwd",d,"--notify","--headless","--",
                      "-c","import time;time.sleep(3);raise SystemExit(7)")
            b=process("run","--agent","fixture","--cwd",d,"--headless","--",
                      "-c","import time;time.sleep(3)")
            aid=first_id(a); bid=first_id(b)
            self.assertNotEqual(aid,bid)
            self.assertEqual(call("disable",aid).returncode,0)
            a.communicate(timeout=15); b.communicate(timeout=15)
            self.assertEqual(a.returncode,7); self.assertEqual(b.returncode,0)
            self.assertEqual(status(aid)["events"][0]["delivery"],"muted")
            self.assertEqual(status(bid)["events"][0]["delivery"],"muted")
    def test_attach_identity_and_exit(self):
        with tempfile.TemporaryDirectory() as d:
            child=subprocess.Popen([sys.executable,"-c","import time;time.sleep(4);raise SystemExit(9)"],
                                   cwd=d,stdin=subprocess.DEVNULL)
            try:
                info=json.loads(call("identify",str(child.pid)).stdout)
                wrong=call("attach","--agent","fixture","--cwd",d,"--pid",str(child.pid),
                           "--creation","0","--image",info["image"])
                self.assertNotEqual(wrong.returncode,0)
                monitor=process("attach","--agent","fixture","--cwd",d,"--pid",str(child.pid),
                                "--creation",info["creation"],"--image",info["image"])
                tid=first_id(monitor)
                duplicate=call("attach","--agent","fixture","--cwd",d,"--pid",str(child.pid),
                               "--creation",info["creation"],"--image",info["image"])
                self.assertEqual(duplicate.returncode,0)
                self.assertEqual(json.loads(duplicate.stdout)["task_id"],tid)
                self.assertEqual(json.loads(duplicate.stdout)["event"],"already_monitored")
                monitor.communicate(timeout=15); child.wait(timeout=10)
                state=status(tid)
                self.assertEqual(state["exit_code"],9)
                self.assertEqual(state["state"],"process_failed")
                self.assertEqual(state["events"][0]["delivery"],"muted")
            finally:
                if child.poll() is None: child.terminate(); child.wait()
    def test_competing_attach_after_verified_owner_exit(self):
        with tempfile.TemporaryDirectory() as d:
            child=subprocess.Popen([sys.executable,"-c","import sys;sys.stdin.read()"],
                                   cwd=d,stdin=subprocess.PIPE)
            departed=subprocess.Popen([sys.executable,"-c","import sys;sys.stdin.read()"],
                                      cwd=d,stdin=subprocess.PIPE)
            monitors=[]
            try:
                with m.Handle(child.pid) as h, m.Handle(departed.pid) as old:
                    creation=h.creation
                    image=Path(h.image).name
                    old_creation=old.creation
                tid=m.new_task(argparse.Namespace(agent="fixture",cwd=d,notify=False,events=m.DEFAULT_EVENTS),"native")
                m.mark_running(tid,child.pid,creation)
                with m.connection() as db:
                    db.execute("UPDATE tasks SET worker_pid=?,worker_creation=? WHERE id=?",
                               (departed.pid,old_creation,tid))
                departed.stdin.close()
                departed.wait(timeout=10)
                self.assertEqual(m.queue_worker_state(departed.pid,old_creation),"gone")
                args=("attach","--agent","fixture","--cwd",d,"--pid",str(child.pid),
                      "--creation",creation,"--image",image,"--mute")
                monitors=[process(*args),process(*args)]
                deadline=time.monotonic()+15
                while all(p.poll() is None for p in monitors) and time.monotonic()<deadline:
                    time.sleep(.05)
                self.assertEqual(sum(p.poll() is not None for p in monitors),1)
                self.assertIn(status(tid)["worker_pid"],[p.pid for p in monitors])
                child.stdin.close()
                child.wait(timeout=10)
                records=[]
                for p in monitors:
                    stdout,stderr=p.communicate(timeout=15)
                    self.assertEqual(p.returncode,0)
                    records.extend(json.loads(line) for line in (stdout+"\n"+stderr).splitlines() if line.startswith("{"))
                self.assertEqual(sum(r.get("event")=="attached" for r in records),1)
                self.assertEqual(sum(r.get("event")=="already_monitored" for r in records),1)
                self.assertEqual({r["task_id"] for r in records},{tid})
                row=status(tid)
                self.assertEqual(row["state"],"process_succeeded")
                self.assertEqual(len(row["events"]),1)
            finally:
                for p in [*monitors,child,departed]:
                    if p.poll() is None:
                        p.terminate()
                    p.wait(timeout=10)
                    for stream in (p.stdin,p.stdout,p.stderr):
                        if stream is not None:
                            stream.close()

    def test_repeated_attach_interruption_then_recover_same_task(self):
        with tempfile.TemporaryDirectory() as d:
            child=subprocess.Popen([sys.executable,"-c","import sys;sys.stdin.read();raise SystemExit(7)"],
                                   cwd=d,stdin=subprocess.PIPE)
            recovery=None
            try:
                with m.Handle(child.pid) as h:
                    creation=h.creation
                    image=Path(h.image).name
                args=("attach","--agent","fixture","--cwd",d,"--pid",str(child.pid),
                      "--creation",creation,"--image",image,"--mute")
                tid=None
                # Inject only wait failure, not a process-wide Ctrl-C signal.
                # Each actual independent monitor exits and relinquishes identity.
                for error,expected in (("KeyboardInterrupt()",130),("OSError(5, 'fixture wait error')",1)):
                    inject=("import importlib.util,sys,pathlib;"
                            "p=pathlib.Path(sys.argv.pop(1));sys.path.insert(0,str(p.parent));"
                            "s=importlib.util.spec_from_file_location('fixture_monitor',p);"
                            "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
                            "m.Handle.wait=lambda self: (_ for _ in ()).throw("+error+");"
                            "sys.exit(m.main())")
                    p=subprocess.run([sys.executable,"-B","-c",inject,str(SCRIPT),*args],
                                     capture_output=True,text=True,timeout=15)
                    self.assertEqual(p.returncode,expected,p.stderr)
                    records=[json.loads(line) for line in p.stderr.splitlines() if line.startswith("{")]
                    self.assertEqual(len(records),2)
                    if tid is None:tid=records[0]["task_id"]
                    self.assertEqual({r["task_id"] for r in records},{tid})
                    row=status(tid)
                    self.assertIsNone(row["ended"])
                    self.assertEqual(row["worker_identity_state"],"gone")
                    self.assertEqual(row["child_identity_state"],"live")
                    self.assertEqual(row["observed_state"],"monitor_lost_child_running")
                    self.assertEqual([e["kind"] for e in row["events"]],["monitor_interrupted:attach"])
                    self.assertIsNone(child.poll())
                recovery=process(*args)
                self.assertEqual(first_id(recovery),tid)
                child.stdin.close()
                child.wait(timeout=10)
                recovery.communicate(timeout=15)
                self.assertEqual(recovery.returncode,0)
                row=status(tid)
                self.assertEqual((row["state"],row["exit_code"]),("process_failed",7))
                self.assertCountEqual([e["kind"] for e in row["events"]],
                                      ["monitor_interrupted:attach","process_failed"])
                self.assertTrue(all(e["delivery"]=="muted" for e in row["events"]))
            finally:
                if child.poll() is None:
                    child.stdin.close()
                    child.wait(timeout=10)
                if recovery is not None and recovery.poll() is None:
                    recovery.terminate()
                    recovery.communicate(timeout=10)

    def test_recover_lost_monitor(self):
        with tempfile.TemporaryDirectory() as d:
            p=process("run","--agent","fixture","--cwd",d,"--headless","--",
                      "-c","import time;time.sleep(5)")
            tid=first_id(p)
            deadline=time.monotonic()+2
            state=status(tid)
            while not state.get("pid") and time.monotonic()<deadline:
                time.sleep(.05)
                state=status(tid)
            self.assertTrue(state.get("pid"))
            # Terminate only the synthetic monitor, not its target.
            p.terminate()
            p.wait(timeout=5)
            p.stdout.close(); p.stderr.close()
            state=status(tid)
            self.assertEqual(state["observed_state"],"monitor_lost_child_running")
            info=json.loads(call("identify",str(state["pid"])).stdout)
            recovery=process("attach","--agent","fixture","--cwd",d,"--pid",str(state["pid"]),
                             "--creation",info["creation"],"--image",info["image"])
            self.assertEqual(first_id(recovery),tid)
            recovery.communicate(timeout=15)
            self.assertEqual(status(tid)["state"],"process_succeeded")

    def test_enable_during_execution(self):
        # Select a nonmatching event so enabling is tested without adding a toast.
        with tempfile.TemporaryDirectory() as d:
            p=process("run","--agent","fixture","--cwd",d,"--headless","--events","process_failed","--",
                      "-c","import time;time.sleep(3)")
            tid=first_id(p)
            self.assertEqual(call("enable",tid).returncode,0)
            p.communicate(timeout=15)
            self.assertEqual(status(tid)["enabled"],1)
            self.assertEqual(status(tid)["events"][0]["delivery"],"muted")
    def test_no_prompt_in_db(self):
        with tempfile.TemporaryDirectory() as d:
            marker="PRIVATE_FIXTURE_MARKER_3B7E8CD1"
            p=process("run","--agent","fixture","--cwd",d,"--headless","--",
                      "-c","print("+repr(marker)+")")
            tid=first_id(p)
            p.communicate(timeout=15)
            self.assertNotIn(marker,json.dumps(status(tid)))
            self.assertNotIn(marker.encode(),m.DB.read_bytes())

class NativePolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old=m.native.DB
        m.native.DB=Path(self.tmp.name)/"tasks.sqlite3"
        self.env=patch.dict(os.environ,{"AGENT_NOTIFY_WRAPPED":"0","AGENT_NOTIFY_MUTE":"0"})
        self.env.start()
        self.toast=patch.object(m.native,"deliver")
        self.deliver=self.toast.start()
    def tearDown(self):
        self.toast.stop()
        self.env.stop()
        m.native.DB=self.old
        self.tmp.cleanup()
    def payload(self,session="fixture-session",turn=None):
        x={"session_id":session,"cwd":self.tmp.name,
           "prompt":"PRIVATE_NATIVE_MARKER_83DF","last_assistant_message":"PRIVATE_NATIVE_MARKER_83DF"}
        if turn is not None: x["turn_id"]=turn
        return x
    def test_native_default_and_duplicate(self):
        x=self.payload()
        m.native.handle("claude","UserPromptSubmit",x)
        m.native.handle("claude","Stop",x)
        m.native.handle("claude","Stop",x)
        self.assertEqual(self.deliver.call_count,1)
        with m.native.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM native_events").fetchone()[0],1)
        self.assertNotIn(b"PRIVATE_NATIVE_MARKER_83DF",m.native.DB.read_bytes())
    def test_global_agent_session_and_next_mute(self):
        x=self.payload()
        m.native.handle("claude","UserPromptSubmit",x)
        sid=m.native.digest("claude:"+x["session_id"])
        with m.native.connection() as db:
            db.execute("INSERT INTO notification_preferences VALUES('global','*','mute')")
        m.native.handle("claude","Stop",x)
        self.assertEqual(self.deliver.call_count,0)
        with m.native.connection() as db:
            db.execute("DELETE FROM notification_preferences")
            db.execute("UPDATE native_sessions SET next_mute=1 WHERE id=?",(sid,))
        m.native.handle("claude","UserPromptSubmit",x)
        m.native.handle("claude","Stop",x)
        self.assertEqual(self.deliver.call_count,0)
        m.native.handle("claude","UserPromptSubmit",x)
        m.native.handle("claude","Stop",x)
        self.assertEqual(self.deliver.call_count,1)
        with m.native.connection() as db:
            db.execute("INSERT INTO notification_preferences VALUES('agent','claude','mute')")
        m.native.handle("claude","UserPromptSubmit",x)
        m.native.handle("claude","Stop",x)
        self.assertEqual(self.deliver.call_count,1)
        y=self.payload("other",turn="1")
        m.native.handle("codex","UserPromptSubmit",y)
        m.native.handle("codex","Stop",y)
        self.assertEqual(self.deliver.call_count,2)
        with m.native.connection() as db:
            db.execute("DELETE FROM notification_preferences")
            db.execute("INSERT INTO notification_preferences VALUES('session',?,'mute')",(sid,))
        m.native.handle("claude","UserPromptSubmit",x)
        m.native.handle("claude","Stop",x)
        self.assertEqual(self.deliver.call_count,2)
    def test_wrapper_suppresses_native_duplicates(self):
        x=self.payload()
        with patch.dict(os.environ,{"AGENT_NOTIFY_WRAPPED":"1"}):
            m.native.handle("claude","UserPromptSubmit",x)
            m.native.handle("claude","Stop",x)
        self.assertEqual(self.deliver.call_count,0)
        with m.native.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM native_sessions").fetchone()[0],0)
    def scoped_task(self, agent="claude", mode="native", scoped=True):
        with patch.object(m,"DB",m.native.DB):
            a=argparse.Namespace(agent=agent,cwd=self.tmp.name,notify=False,events=m.DEFAULT_EVENTS)
            return m.new_task(a,mode,scoped=scoped)

    def test_scoped_owner_expires_on_terminal_task(self):
        tid=self.scoped_task()
        x=self.payload()
        with patch.dict(os.environ,{"AGENT_NOTIFY_WRAPPED":"1","AGENT_NOTIFY_OWNER_TASK":tid}):
            m.native.handle("claude","UserPromptSubmit",x)
            m.native.handle("claude","Stop",x)
            self.assertEqual(self.deliver.call_count,0)
            with m.native.connection() as db:
                self.assertEqual(db.execute("SELECT delivery FROM native_events").fetchone()[0],"suppressed-owner")
            with patch.object(m,"DB",m.native.DB):
                m.event(tid,"process_succeeded",0)
            m.native.handle("claude","UserPromptSubmit",x)
            m.native.handle("claude","Stop",x)
        self.assertEqual(self.deliver.call_count,1)

    def test_scoped_owner_lost_midturn_restores_native_delivery(self):
        tid=self.scoped_task()
        x=self.payload()
        with patch.dict(os.environ,{"AGENT_NOTIFY_WRAPPED":"1","AGENT_NOTIFY_OWNER_TASK":tid}):
            m.native.handle("claude","UserPromptSubmit",x)
            with m.native.connection() as db:
                db.execute("UPDATE tasks SET worker_creation='different-process' WHERE id=?",(tid,))
            m.native.handle("claude","Stop",x)
        self.assertEqual(self.deliver.call_count,1)

    def test_wrong_agent_or_unregistered_owner_never_suppresses(self):
        for tid in (self.scoped_task(agent="copilot"),self.scoped_task(scoped=False),"a"*32,"invalid",""):
            x=self.payload(session=tid or "empty-owner")
            with patch.dict(os.environ,{"AGENT_NOTIFY_WRAPPED":"1","AGENT_NOTIFY_OWNER_TASK":tid}):
                m.native.handle("claude","UserPromptSubmit",x)
                m.native.handle("claude","Stop",x)
        self.assertEqual(self.deliver.call_count,5)

    def test_explicit_global_environment_mute_is_preserved(self):
        tid=self.scoped_task()
        with patch.dict(os.environ,{"AGENT_NOTIFY_MUTE":"1","AGENT_NOTIFY_OWNER_TASK":tid,"AGENT_NOTIFY_WRAPPED":"1"}):
            m.native.handle("claude","UserPromptSubmit",self.payload())
            m.native.handle("claude","Stop",self.payload())
        self.assertEqual(self.deliver.call_count,0)

    def test_real_worker_creation_identity(self):
        with m.Handle(os.getpid()) as h:
            self.assertTrue(m.native.live_worker(os.getpid(),h.creation))
            self.assertFalse(m.native.live_worker(os.getpid(),"wrong"))
        self.assertFalse(m.native.live_worker(0,"wrong"))

    def test_persistent_acpx_preserves_legacy_mute_without_scoped_identity(self):
        tid=self.scoped_task()
        with patch.dict(os.environ,{"AGENT_NOTIFY_WRAPPED":"1","AGENT_NOTIFY_OWNER_TASK":tid,
                                    "AGENT_NOTIFY_TASK_ID":tid,"AGENT_NOTIFY_MUTE":"0"}):
            for env,muted in ((m.observer_environment(),False),(m.queue_environment(True),False),
                              (m.queue_environment(False),True)):
                self.assertEqual(env["AGENT_NOTIFY_WRAPPED"],"1")
                self.assertEqual(env["AGENT_NOTIFY_MUTE"],"1" if muted else "0")
                self.assertNotIn("AGENT_NOTIFY_OWNER_TASK",env)
                self.assertNotIn("AGENT_NOTIFY_TASK_ID",env)
            env=m.observer_environment(tid,False)
            self.assertEqual(env["AGENT_NOTIFY_OWNER_TASK"],tid)
            self.assertEqual(env["AGENT_NOTIFY_MUTE"],"0")

    def test_lost_scoped_observer_recovery_is_guarded_and_idempotent(self):
        tid=self.scoped_task()
        x=self.payload()
        with patch.dict(os.environ,{"AGENT_NOTIFY_WRAPPED":"1","AGENT_NOTIFY_OWNER_TASK":tid}):
            m.native.handle("claude","UserPromptSubmit",x)
            m.native.handle("claude","Stop",x)
        with patch.object(m,"DB",m.native.DB):
            with m.connection() as db:
                self.assertEqual(db.execute("SELECT task_id FROM scoped_observer_events").fetchone()[0],tid)
                db.execute("UPDATE tasks SET pid=?,creation=? WHERE id=?",(12345,"old-child",tid))
            result=[]
            with patch.object(m,"emit",side_effect=result.append),patch.object(m,"queue_worker_state",return_value="unknown"):
                self.assertEqual(m.observer_recover(argparse.Namespace(id=tid,apply=True)),2)
            self.assertFalse(result[-1]["claimed_interruption"])
            before=m.DB.read_bytes()
            with patch.object(m,"emit",side_effect=result.append),patch.object(m,"queue_worker_state",return_value="gone"):
                self.assertEqual(m.observer_recover(argparse.Namespace(id=tid,apply=False)),0)
                self.assertEqual(m.DB.read_bytes(),before)
                self.assertEqual(result[-1]["decision"],"recoverable_interruption")
                self.assertEqual(m.observer_recover(argparse.Namespace(id=tid,apply=True)),0)
                self.assertTrue(result[-1]["claimed_interruption"])
                self.assertEqual(m.observer_recover(argparse.Namespace(id=tid,apply=True)),0)
                self.assertFalse(result[-1]["claimed_interruption"])
            with m.connection() as db:
                row=db.execute("SELECT state,exit_code FROM tasks WHERE id=?",(tid,)).fetchone()
                self.assertEqual(tuple(row),("monitor_interrupted",None))
                self.assertEqual([tuple(r) for r in db.execute("SELECT kind,delivery FROM events")],
                                 [("monitor_interrupted","muted")])

    def test_observer_recovery_rechecks_identity_at_claim(self):
        tid=self.scoped_task()
        with patch.dict(os.environ,{"AGENT_NOTIFY_WRAPPED":"1","AGENT_NOTIFY_OWNER_TASK":tid}):
            m.native.handle("claude","UserPromptSubmit",self.payload())
            m.native.handle("claude","Stop",self.payload())
        with patch.object(m,"DB",m.native.DB),patch.object(m,"emit"):
            with m.connection() as db:
                db.execute("UPDATE tasks SET pid=?,creation=? WHERE id=?",(12345,"old-child",tid))
            with patch.object(m,"queue_worker_state",side_effect=["gone","gone","live","gone"]):
                self.assertEqual(m.observer_recover(argparse.Namespace(id=tid,apply=True)),2)
            with m.connection() as db:
                self.assertIsNone(db.execute("SELECT ended FROM tasks WHERE id=?",(tid,)).fetchone()[0])

    def test_scope_classifies_only_explicit_acpx_exec(self):
        def owner(mode,args):
            return m.one_shot_owner(argparse.Namespace(mode=mode,agent="claude",args=args))
        self.assertTrue(owner("native",["--print","fixture"]))
        self.assertTrue(owner("acpx",["--auth-policy","fail","claude","exec","fixture"]))
        self.assertTrue(owner("acpx",["--","--cwd=claude","claude","exec","claude"]))
        for args in (["claude","prompt","fixture"],["claude","sessions","new"],["claude","fixture"],
                     ["--cwd","claude","exec"],["--unknown","claude","exec"],["--cwd"]):
            self.assertFalse(owner("acpx",args))

    def test_intervention_and_completion_distinct(self):
        x=self.payload()
        m.native.handle("claude","UserPromptSubmit",x)
        x["notification_type"]="permission_prompt"
        m.native.handle("claude","Notification",x)
        m.native.handle("claude","Notification",x)
        m.native.handle("claude","Stop",x)
        x["notification_type"]="idle_prompt"
        m.native.handle("claude","Notification",x)
        self.assertEqual(self.deliver.call_count,2)
    def test_antigravity_fully_idle_only(self):
        x={"conversationId":"fixture","executionNum":0,"fullyIdle":False,"terminationReason":"model_stop"}
        m.native.handle("antigravity","Stop",x)
        self.assertEqual(self.deliver.call_count,0)
        x["fullyIdle"]=True
        m.native.handle("antigravity","Stop",x)
        m.native.handle("antigravity","Stop",x)
        self.assertEqual(self.deliver.call_count,1)
    def test_delayed_codex_events_do_not_reopen_old_turn(self):
        a=self.payload(turn="turn-one")
        b=self.payload(turn="turn-two")
        m.native.handle("codex","UserPromptSubmit",a)
        m.native.handle("codex","Stop",a)
        m.native.handle("codex","UserPromptSubmit",b)
        m.native.handle("codex","UserPromptSubmit",a)  # late replay
        m.native.handle("codex","Interrupt",a)
        m.native.handle("codex","Stop",b)
        m.native.handle("codex","Stop",a)  # late terminal replay
        self.assertEqual(self.deliver.call_count,2)
        with m.native.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM native_events").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT sequence FROM native_sessions").fetchone()[0],2)
    def test_delayed_antigravity_terminal_event(self):
        x={"conversationId":"fixture","executionNum":1,"fullyIdle":True,"terminationReason":"model_stop"}
        m.native.handle("antigravity","Stop",x)
        m.native.handle("antigravity","Stop",dict(x,executionNum=2))
        m.native.handle("antigravity","Stop",x)
        self.assertEqual(self.deliver.call_count,2)
    def test_opencode_delayed_terminal_event_ignored(self):
        a=self.payload(turn="one")
        b=self.payload(turn="two")
        m.native.handle("opencode","start",a)
        m.native.handle("opencode","complete",a)
        m.native.handle("opencode","start",b)
        m.native.handle("opencode","turn_failed",a)
        m.native.handle("opencode","complete",b)
        self.assertEqual(self.deliver.call_count,2)
        self.assertEqual([call.args[2] for call in self.deliver.call_args_list],
                         ["turn_completed","turn_completed"])
    def test_codex_terminal_binds_identity_after_idless_start(self):
        x=self.payload()
        m.native.handle("codex","UserPromptSubmit",x)
        m.native.handle("codex","Stop",dict(x,turn_id="one"))
        m.native.handle("codex","Stop",dict(x,turn_id="one"))
        self.assertEqual(self.deliver.call_count,1)
    def test_stable_turn_upgrade_seeds_retained_identity(self):
        a=self.payload(turn="one")
        b=self.payload(turn="two")
        m.native.handle("codex","UserPromptSubmit",a)
        m.native.handle("codex","Stop",a)
        with m.native.connection() as db:
            db.execute("DROP TABLE native_turn_ids")
        m.native.handle("codex","UserPromptSubmit",b)
        m.native.handle("codex","Stop",b)
        m.native.handle("codex","Stop",a)
        self.assertEqual(self.deliver.call_count,2)
    def test_diagnostic_classifier(self):
        for agent,args in [("codex",["--version"]),("claude",["--help"]),("opencode",["debug","paths"])]:
            self.assertTrue(m.routine_diagnostic(argparse.Namespace(agent=agent,args=args,mode="native")))
        self.assertTrue(m.routine_diagnostic(argparse.Namespace(agent="codex",args=["codex","sessions","list"],mode="acpx")))
        self.assertFalse(m.routine_diagnostic(argparse.Namespace(agent="codex",args=["exec","review"],mode="native")))

if __name__=="__main__":
    unittest.main(verbosity=2)
