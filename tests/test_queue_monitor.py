"""Detached ACPX protocol/monitor acceptance with isolated state and no AI calls."""
import argparse
import base64
import importlib.util
import json
import os
import sqlite3
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT=Path(__file__).resolve().parents[1]/"bin/agent-notify.py"
sys.path.insert(0,str(SCRIPT.parent))
spec=importlib.util.spec_from_file_location("queue_monitor_fixture",SCRIPT)
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
RECORD="record-fixture"
REQUEST="request-fixture"

def observed(kind="turn_result", request=REQUEST, record=RECORD, result=None):
    cursor=base64.urlsafe_b64encode(json.dumps([record,1]).encode()).decode().rstrip("=")
    return {"type":kind,"requestId":request,"cursor":cursor,
            "result":result or {"status":"completed","stopReason":"end_turn"}}

class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.old=m.DB
        m.DB=self.root/"tasks.sqlite3"
    def tearDown(self):
        m.DB=self.old
        self.tmp.cleanup()
    def task(self):
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.QUEUE_EVENTS)
        tid=m.new_task(a,"acpx-queue")
        with m.connection() as db:
            db.execute("INSERT INTO queued_requests VALUES(?,?,?,?)",(tid,RECORD,REQUEST,"fixture-session"))
            db.execute("UPDATE tasks SET worker_pid=0,worker_creation='',state='queued' WHERE id=?",(tid,))
        return tid
    def row(self,tid):
        with m.connection() as db:
            return dict(db.execute("SELECT * FROM tasks WHERE id=?",(tid,)).fetchone())
    def test_queue_protocol_exact_versions(self):
        prefix=self.root/"npm"
        entry=prefix/"node_modules/acpx/dist/cli.js"
        entry.parent.mkdir(parents=True)
        entry.write_text("// fixture, not executed",encoding="utf-8")
        package=entry.parent.parent/"package.json"
        with patch.object(m,"exe",side_effect=lambda name: str(prefix/name)):
            for version in ("0.23.0","0.24.0"):
                with self.subTest(version=version):
                    package.write_text(json.dumps({"version":version}),encoding="utf-8")
                    self.assertEqual(m.acpx_queue_command("fixture",self.root),
                        [str(prefix/"node.exe"),str(entry),"--cwd",str(self.root.resolve()),
                         "--format","json","--json-strict","--suppress-reads"])
            for version in ("0.22.0","0.24.1","0.25.0","0.24.0-rc.1",None,[],{}):
                with self.subTest(version=version):
                    package.write_text(json.dumps({"version":version}),encoding="utf-8")
                    with self.assertRaises(ValueError):
                        m.acpx_queue_command("fixture",self.root)
            package.write_text(json.dumps({"version":"0.24.0"}),encoding="utf-8")
            entry.unlink()
            with self.assertRaises(ValueError):
                m.acpx_queue_command("fixture",self.root)
    def test_ack_exact_scope_and_request(self):
        ack={"action":"prompt_queued","acpxRecordId":RECORD,"requestId":REQUEST}
        self.assertEqual(m.queue_ack(json.dumps(ack),RECORD),REQUEST)
        for value in ("",json.dumps(ack)+"\n"+json.dumps(ack),json.dumps(dict(ack,acpxRecordId="other")),json.dumps(dict(ack,requestId="bad id"))):
            with self.subTest(value=value), self.assertRaises(ValueError):
                m.queue_ack(value,RECORD)
    def test_ack_is_not_completion(self):
        tid=self.task()
        self.assertEqual(self.row(tid)["state"],"queued")
        self.assertIsNone(self.row(tid)["ended"])
        with m.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0],0)
    def test_other_request_never_settles_target(self):
        self.assertIsNone(m.queue_observation(observed(request="other"),RECORD,REQUEST))
        self.assertEqual(m.queue_observation(observed("turn_started"),RECORD,REQUEST),"running")
        self.assertIsNone(m.queue_observation(observed("message"),RECORD,REQUEST))
        self.assertEqual(m.queue_observation(observed(),RECORD,REQUEST),"turn_completed")
    def test_foreign_record_even_matching_request_is_refused(self):
        with self.assertRaises(ValueError):
            m.queue_observation(observed(record="other"),RECORD,REQUEST)
    def test_terminal_mapping_is_conservative(self):
        cases=[
            ({"status":"cancelled"},"cancelled"),
            ({"status":"failed","error":{"message":"private marker"}},"turn_failed"),
            ({"status":"failed","error":{"detailCode":"WATCH_OUTCOME_UNKNOWN"}},"outcome_unknown"),
            ({"status":"completed","stopReason":"max_tokens"},"turn_stopped"),
            ({"status":"completed","stopReason":"cancelled"},"cancelled"),
            ({"status":"completed","stopReason":"unknown-new-reason"},"outcome_unknown"),
            ({"status":"completed"},"outcome_unknown"),
        ]
        for result,expected in cases:
            with self.subTest(result=result):
                self.assertEqual(m.queue_observation(observed(result=result),RECORD,REQUEST),expected)
    def test_malformed_cursor_is_refused(self):
        for cursor in ("!", "a", "e30", "", None):
            with self.subTest(cursor=cursor), self.assertRaises(ValueError):
                m.queue_observation(dict(observed(),cursor=cursor),RECORD,REQUEST)
    def test_watch_timeout_keeps_task_recoverable(self):
        tid=self.task()
        fake=[sys.executable,"-c","import time; time.sleep(10)"]
        with patch.object(m,"acpx_queue_command",return_value=fake):
            self.assertEqual(m.queue_watch(argparse.Namespace(id=tid,watch_timeout=1)),2)
        row=self.row(tid)
        self.assertIsNone(row["ended"])
        self.assertEqual(row["state"],"outcome_unknown")
        with m.connection() as db:
            self.assertEqual(db.execute("SELECT kind FROM events WHERE task_id=?",(tid,)).fetchone()[0],"monitor_interrupted")
    def test_replay_recovers_outcome_and_deduplicates(self):
        tid=self.task()
        m.queue_unknown(tid)
        other=observed(request="unrelated")
        terminal=observed()
        code="import json; print("+repr(json.dumps(other))+"); print("+repr(json.dumps(terminal))+"); print("+repr(json.dumps(terminal))+")"
        with patch.object(m,"acpx_queue_command",return_value=[sys.executable,"-c",code]):
            self.assertEqual(m.queue_watch(argparse.Namespace(id=tid,watch_timeout=5)),0)
            self.assertEqual(m.queue_watch(argparse.Namespace(id=tid,watch_timeout=5)),0)
        self.assertEqual(self.row(tid)["state"],"turn_completed")
        with m.connection() as db:
            kinds={r[0] for r in db.execute("SELECT kind FROM events WHERE task_id=?",(tid,))}
        self.assertEqual(kinds,{"monitor_interrupted","turn_completed"})
    def test_foreign_journal_never_marks_completion(self):
        tid=self.task()
        code="print("+repr(json.dumps(observed(record="foreign")))+")"
        with patch.object(m,"acpx_queue_command",return_value=[sys.executable,"-c",code]):
            self.assertEqual(m.queue_watch(argparse.Namespace(id=tid,watch_timeout=5)),2)
        self.assertIsNone(self.row(tid)["ended"])
    def test_active_watcher_cannot_be_claimed_by_another_process(self):
        tid=self.task()
        with patch.object(m,"queue_worker_state",return_value="live"), m.connection() as db:
            db.execute("UPDATE tasks SET worker_pid=?,worker_creation='fixture' WHERE id=?",(os.getpid()+1000,tid))
        with patch.object(m,"queue_worker_state",return_value="live"):
            self.assertIsNone(m.queue_claim(tid))
        self.assertEqual(self.row(tid)["state"],"queued")
    def test_raw_journal_content_not_persisted(self):
        tid=self.task()
        data=observed("message")
        data["message"]={"private":"SYNTHETIC_PRIVATE_MARKER_781"}
        code="print("+repr(json.dumps(data))+"); print("+repr(json.dumps(observed()))+")"
        with patch.object(m,"acpx_queue_command",return_value=[sys.executable,"-c",code]):
            self.assertEqual(m.queue_watch(argparse.Namespace(id=tid,watch_timeout=5)),0)
        self.assertNotIn(b"SYNTHETIC_PRIVATE_MARKER_781",m.DB.read_bytes())
    def test_identity_lookup_timeout_does_not_submit(self):
        prompt=self.root/"prompt.txt"
        prompt.write_text("private fixture")
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.DEFAULT_EVENTS,
                              session="fixture-session",record=RECORD,file=str(prompt),watch_timeout=5,submit_timeout=120,
                              timeout=5,auth_policy="fail",permission_policy=None)
        with patch.object(m,"acpx_queue_command",return_value=["node","acpx","--cwd",str(self.root)]), \
             patch.object(m.subprocess,"run",side_effect=subprocess.TimeoutExpired([],15)) as run:
            with self.assertRaises(ValueError):
                m.queue_register(a)
            self.assertEqual(run.call_count,1)
        with m.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],0)

    def test_submission_without_ack_never_retries(self):
        prompt=self.root/"prompt.txt"
        prompt.write_text("private fixture")
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.DEFAULT_EVENTS,
                              session="fixture-session",record=RECORD,file=str(prompt),watch_timeout=5,submit_timeout=120,
                              timeout=5,auth_policy="fail",permission_policy=None)
        side=[subprocess.CompletedProcess([],0,RECORD+"\n",""),
              subprocess.CompletedProcess([],1,"","")]
        with patch.object(m,"acpx_queue_command",return_value=["node","acpx","--cwd",str(self.root)]), \
             patch.object(m.subprocess,"run",side_effect=side) as run, patch.object(m.subprocess,"Popen") as spawn:
            self.assertEqual(m.queue_register(a),1)
            self.assertEqual(run.call_count,2)
            spawn.assert_not_called()
        with m.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM tasks").fetchone()[0],"monitor_interrupted")
            self.assertIsNone(db.execute("SELECT request_id FROM queued_requests").fetchone()[0])

    def test_ack_persistence_failure_exposes_receipt_and_allows_recovery(self):
        prompt=self.root/"prompt.txt"
        prompt.write_text("private fixture")
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.DEFAULT_EVENTS,
                              session="fixture-session",record=RECORD,file=str(prompt),watch_timeout=5,submit_timeout=120,
                              timeout=9,auth_policy="fail",permission_policy=None)
        ack=json.dumps({"action":"prompt_queued","acpxRecordId":RECORD,"requestId":REQUEST})
        side=[subprocess.CompletedProcess([],0,RECORD+"\n",""),subprocess.CompletedProcess([],0,ack,"")]
        output=[]
        with patch.object(m,"acpx_queue_command",return_value=["node","acpx","--cwd",str(self.root)]), \
             patch.object(m.subprocess,"run",side_effect=side) as run, \
             patch.object(m,"queue_save_ack",side_effect=sqlite3.OperationalError("fixture")), \
             patch.object(m.subprocess,"Popen") as spawn, patch.object(m,"emit",side_effect=lambda value,*args: output.append(value)):
            self.assertEqual(m.queue_register(a),1)
            self.assertEqual(run.call_args_list[1].kwargs["timeout"],120)
            spawn.assert_not_called()
        receipt=next(v for v in output if v.get("state")=="acknowledged_persistence_failed")
        self.assertEqual(receipt["record_id"],RECORD)
        self.assertEqual(receipt["request_id"],REQUEST)
        self.assertEqual(receipt["state"],"acknowledged_persistence_failed")
        tid=receipt["task_id"]
        self.assertIsNone(self.row(tid)["ended"])
        with patch.object(m,"queue_worker_state",return_value="gone"):
            m.queue_save_ack(tid,RECORD,REQUEST,recovery=True)
            with self.assertRaises(ValueError):
                m.queue_save_ack(tid,RECORD,"wrong-request",recovery=True)
        code="print("+repr(json.dumps(observed()))+")"
        with patch.object(m,"acpx_queue_command",return_value=[sys.executable,"-c",code]):
            self.assertEqual(m.queue_watch(argparse.Namespace(id=tid,watch_timeout=5)),0)
        self.assertEqual(self.row(tid)["state"],"turn_completed")

    def test_optional_execution_deadline_and_independent_ack_wait(self):
        prompt=self.root/"prompt.txt"
        prompt.write_text("synthetic fixture")
        ack=json.dumps({"action":"prompt_queued","acpxRecordId":RECORD,"requestId":REQUEST})
        for execution_timeout in (None, 900):
            with self.subTest(execution_timeout=execution_timeout):
                a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,
                    events=m.DEFAULT_EVENTS,session="fixture-session",record=RECORD,file=str(prompt),
                    watch_timeout=5,submit_timeout=37,timeout=execution_timeout,
                    auth_policy="fail",permission_policy=None)
                side=[subprocess.CompletedProcess([],0,RECORD+"\n",""),
                      subprocess.CompletedProcess([],0,ack,"")]
                with patch.object(m,"acpx_queue_command",return_value=["node","acpx","--cwd",str(self.root)]), \
                     patch.object(m.subprocess,"run",side_effect=side) as run, \
                     patch.object(m.subprocess,"Popen") as spawn, \
                     patch.object(m,"queue_save_ack"):
                    spawn.return_value.pid=12345
                    self.assertEqual(m.queue_register(a),0)
                    cmd=run.call_args_list[1].args[0]
                    self.assertEqual(run.call_args_list[1].kwargs["timeout"],37)
                    self.assertIn("--no-wait",cmd)
                    if execution_timeout is None:
                        self.assertNotIn("--timeout",cmd)
                    else:
                        self.assertEqual(cmd[cmd.index("--timeout")+1],"900")
                    spawn.assert_called_once()

    def test_invalid_deadlines_refused_before_submission(self):
        prompt=self.root/"prompt.txt"
        prompt.write_text("synthetic fixture")
        for timeout,submit,watch in ((0,120,5),(-1,120,5),(86401,120,5),
                                     (None,0,5),(None,86401,5),(None,120,0)):
            with self.subTest(timeout=timeout,submit=submit,watch=watch):
                a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,
                    events=m.DEFAULT_EVENTS,session="fixture-session",record=RECORD,file=str(prompt),
                    watch_timeout=watch,submit_timeout=submit,timeout=timeout,
                    auth_policy="fail",permission_policy=None)
                with patch.object(m.subprocess,"run") as run:
                    with self.assertRaises(ValueError):
                        m.queue_register(a)
                    run.assert_not_called()

    def test_unacknowledged_task_cannot_be_claimed(self):
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.QUEUE_EVENTS)
        tid=m.new_task(a,"acpx-queue",(RECORD,"fixture-session"))
        with self.assertRaises(ValueError): m.queue_claim(tid)
        with self.assertRaises(ValueError): m.queue_save_ack(tid,"foreign",REQUEST,recovery=True)
        with patch.object(m,"queue_worker_state",return_value="live"):
            with self.assertRaises(ValueError): m.queue_save_ack(tid,RECORD,REQUEST,recovery=True)

    def test_recovery_preview_no_database_creation(self):
        self.assertFalse(m.DB.exists())
        self.assertEqual(m.queue_recovery_plan(10),[])
        self.assertFalse(m.DB.exists())

    def test_recovery_plan_protects_active_and_unverifiable_owners(self):
        tid=self.task()
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.QUEUE_EVENTS)
        missing=m.new_task(a,"acpx-queue",("record-other","fixture-session"))
        with patch.object(m,"queue_worker_state",return_value="unknown"):
            plan={r["task_id"]:r["decision"] for r in m.queue_recovery_plan(10)}
        self.assertEqual(plan[tid],"owner_unknown")
        self.assertEqual(plan[missing],"missing_acknowledgement")
        with patch.object(m,"queue_worker_state",return_value="live"):
            self.assertEqual(next(r for r in m.queue_recovery_plan(10) if r["task_id"]==tid)["decision"],"owner_live")

    def test_recovery_preview_and_limit_preserve_database(self):
        tid=self.task()
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.QUEUE_EVENTS)
        other=m.new_task(a,"acpx-queue",("record-other","fixture-session"))
        m.queue_save_ack(other,"record-other","request-other")
        before=m.DB.read_bytes()
        plan=m.queue_recovery_plan(1)
        self.assertEqual([r["decision"] for r in plan],["recoverable","deferred_limit"])
        self.assertEqual(plan[0]["task_id"],tid)
        self.assertEqual(m.DB.read_bytes(),before)

    def test_recovery_rotation_advances_past_repeated_unsettled_watchers(self):
        first=self.task()
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.QUEUE_EVENTS)
        others=[]
        for i in range(2):
            record="fair-record-"+str(i)
            tid=m.new_task(a,"acpx-queue",(record,"fixture-session"))
            m.queue_save_ack(tid,record,"fair-request-"+str(i))
            others.append(tid)
        with m.connection() as db:
            for i,tid in enumerate([first,*others]):
                db.execute("UPDATE tasks SET started=? WHERE id=?",
                           ("2020-01-01T00:00:0"+str(i)+"+00:00",tid))
        chosen=[]
        def watcher(*args,**kwargs):
            chosen.append(args[0][4])
            return subprocess.CompletedProcess([],1)
        args=argparse.Namespace(apply=True,limit=1,parallel=1,watch_timeout=5)
        with patch.object(m,"run_contained_watcher",side_effect=watcher),patch.object(m,"emit"):
            for i in range(4):
                self.assertEqual(m.queue_recover(args),2)
        self.assertEqual(chosen,[first,*others,first])
        with m.read_connection() as db:
            attempts=db.execute("SELECT attempts,outcome FROM queue_recovery_attempts WHERE task_id=?",(first,)).fetchone()
            self.assertEqual(tuple(attempts),(2,"unsettled"))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0],0)

    def test_scheduled_backoff_and_manual_override(self):
        tid=self.task()
        a=argparse.Namespace(apply=True,limit=1,parallel=1,watch_timeout=5)
        with patch.object(m,"run_contained_watcher",return_value=subprocess.CompletedProcess([],1)) as run, patch.object(m,"emit"):
            self.assertEqual(m.recovery_cycle(a),2)
            self.assertEqual(m.recovery_cycle(a),0)
            self.assertEqual(run.call_count,1)
            row=m.queue_recovery_plan(1,backoff=True)[0]
            self.assertEqual(row["decision"],"deferred_cooldown")
            self.assertEqual(row["recovery_attempts"],1)
            self.assertEqual(m.queue_recover(a),2)
            self.assertEqual(run.call_count,2)
        with m.connection() as db:
            db.execute("UPDATE queue_recovery_attempts SET selected_at='2000-01-01T00:00:00+00:00'")
        self.assertEqual(m.queue_recovery_plan(1,backoff=True)[0]["decision"],"recoverable")
        self.assertEqual([m.recovery_delay(i) for i in (1,2,3,4,100)], [900,1800,3600,7200,7200])

    def test_cooldown_preview_is_read_only_and_future_clock_visible(self):
        tid=self.task()
        m.queue_recovery_plan(1,reserve=True)
        with m.connection() as db:
            db.execute("UPDATE queue_recovery_attempts SET selected_at='2099-01-01T00:00:00+00:00'")
        before=m.DB.read_bytes()
        self.assertEqual(m.queue_recovery_plan(1,backoff=True)[0]["decision"],"deferred_clock")
        self.assertEqual(m.DB.read_bytes(),before)

    def test_cycle_status_claim_and_stale_finish(self):
        self.assertFalse(m.DB.exists())
        out=[]
        with patch.object(m,"emit",side_effect=out.append):
            m.recovery_health(None)
        self.assertEqual(out,[{"last_cycle":None}])
        self.assertFalse(m.DB.exists())
        cid=m.cycle_begin()
        self.assertIsNotNone(cid)
        self.assertIsNone(m.cycle_begin())
        m.cycle_finish(cid,"settled",{})
        newer=m.cycle_begin()
        self.assertNotEqual(cid,newer)
        m.cycle_finish(cid,"error",{})
        with patch.object(m,"emit",side_effect=out.append),patch.object(m,"queue_worker_state",return_value="gone"):
            m.recovery_health(None)
        self.assertEqual(out[-1]["last_cycle"]["cycle_id"],newer)
        self.assertEqual(out[-1]["last_cycle"]["status"],"interrupted")
        with patch.object(m,"queue_worker_state",return_value="unknown"):
            self.assertIsNone(m.cycle_begin())
        with patch.object(m,"queue_worker_state",return_value="gone"):
            self.assertIsNotNone(m.cycle_begin())

    def test_cycle_error_persisted_without_raw_exception(self):
        self.task()
        a=argparse.Namespace(apply=True,limit=1,parallel=1,watch_timeout=5)
        with patch.object(m,"apply_queue_recovery",side_effect=RuntimeError("private fixture content")):
            with self.assertRaises(RuntimeError):
                m.recovery_cycle(a)
        out=[]
        before=m.DB.read_bytes()
        with patch.object(m,"emit",side_effect=out.append):
            self.assertEqual(m.recovery_health(None),0)
        self.assertEqual(out[-1]["last_cycle"]["status"],"error")
        self.assertNotIn("private fixture content",str(out))
        self.assertEqual(m.DB.read_bytes(),before)

    def test_reservation_survives_interruption_and_preview_is_read_only(self):
        first=self.task()
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.QUEUE_EVENTS)
        second=m.new_task(a,"acpx-queue",("second-record","fixture-session"))
        m.queue_save_ack(second,"second-record","second-request")
        with m.connection() as db:
            db.execute("UPDATE tasks SET started='2000-01-01' WHERE id=?",(first,))
        selected=m.queue_recovery_plan(1,reserve=True)[0]
        self.assertEqual(selected["task_id"],first)
        before=m.DB.read_bytes()
        preview=m.queue_recovery_plan(1)
        self.assertEqual(preview[0]["task_id"],second)
        self.assertEqual(next(i for i in preview if i["task_id"]==first)["last_recovery_outcome"],"selected")
        self.assertEqual(m.DB.read_bytes(),before)
        m.queue_recovery_plan(1,reserve=True)
        latest=m.queue_recovery_plan(1,reserve=True)[0]
        self.assertEqual(latest["task_id"],first)
        m.record_queue_recovery_outcome(selected,{"watcher_exit":1,"ended":False,
            "state":"queued","delivery_pending_or_unknown":False})
        with m.read_connection() as db:
            row=db.execute("SELECT ordinal,outcome FROM queue_recovery_attempts WHERE task_id=?",(first,)).fetchone()
            self.assertEqual(tuple(row),(latest["attempt_ordinal"],"selected"))

    def test_reservation_never_selects_live_or_unknown_owners(self):
        tid=self.task()
        before=m.DB.read_bytes()
        for state in ("live","unknown"):
            with patch.object(m,"queue_worker_state",return_value=state):
                plan=m.queue_recovery_plan(1,reserve=True)
                self.assertEqual(plan[0]["decision"],"owner_"+state)
                self.assertEqual(plan[0]["recovery_attempts"],0)
        self.assertEqual(m.DB.read_bytes(),before)

    def test_unknown_worker_cannot_be_claimed_or_replaced(self):
        tid=self.task()
        with m.connection() as db:
            db.execute("UPDATE tasks SET worker_pid=12345,worker_creation='unknown' WHERE id=?",(tid,))
        with patch.object(m,"queue_worker_state",return_value="unknown"):
            self.assertIsNone(m.queue_claim(tid))
            with self.assertRaises(ValueError):
                m.queue_save_ack(tid,RECORD,REQUEST,recovery=True)

    def test_worker_identity_requires_positive_evidence(self):
        self.assertEqual(m.queue_worker_state(0,""),"unowned")
        self.assertEqual(m.queue_worker_state(0,"bad"),"unknown")
        with patch.object(m,"Handle",side_effect=OSError(5,"OpenProcess")):
            self.assertEqual(m.queue_worker_state(12345,"fixture"),"unknown")
        with patch.object(m,"Handle",side_effect=OSError(87,"OpenProcess")):
            self.assertEqual(m.queue_worker_state(12345,"fixture"),"gone")
        with m.Handle(os.getpid()) as current:
            self.assertEqual(m.queue_worker_state(os.getpid(),current.creation),"live")
            self.assertEqual(m.queue_worker_state(os.getpid(),"other-creation"),"gone")

    def test_batch_recovery_invokes_only_watch_and_reports_unsettled(self):
        tid=self.task()
        a=argparse.Namespace(apply=True,limit=10,parallel=2,watch_timeout=5)
        output=[]
        with patch.object(m,"run_contained_watcher",return_value=subprocess.CompletedProcess([],0)) as run, patch.object(m,"emit",side_effect=output.append):
            self.assertEqual(m.queue_recover(a),2)
        self.assertEqual(run.call_count,1)
        self.assertEqual(run.call_args.args[0][3:],["queue-watch",tid,"--watch-timeout","5"])
        self.assertFalse(output[0]["results"][0]["ended"])
        self.assertEqual(self.row(tid)["state"],"queued")

    def test_batch_recovery_rejects_failed_watcher_even_when_terminal(self):
        tid=self.task()
        a=argparse.Namespace(apply=True,limit=10,parallel=1,watch_timeout=5)
        def fail_after_terminal(*args,**kwargs):
            m.event(tid,"turn_completed")
            return subprocess.CompletedProcess([],1)
        output=[]
        with patch.object(m,"run_contained_watcher",side_effect=fail_after_terminal), patch.object(m,"emit",side_effect=output.append):
            self.assertEqual(m.queue_recover(a),2)
        self.assertTrue(output[0]["results"][0]["ended"])
        self.assertEqual(output[0]["results"][0]["watcher_exit"],1)

    def test_batch_recovery_reports_unsettled_delivery(self):
        tid=self.task()
        a=argparse.Namespace(apply=True,limit=10,parallel=1,watch_timeout=5)
        def claimed_after_terminal(*args,**kwargs):
            m.event(tid,"turn_completed")
            with m.connection() as db:
                db.execute("UPDATE events SET delivery='claimed' WHERE task_id=?",(tid,))
            return subprocess.CompletedProcess([],0)
        output=[]
        with patch.object(m,"run_contained_watcher",side_effect=claimed_after_terminal), patch.object(m,"emit",side_effect=output.append):
            self.assertEqual(m.queue_recover(a),2)
        self.assertTrue(output[0]["results"][0]["delivery_pending_or_unknown"])

    def test_history_plan_preserves_claimed_active_and_queue_records(self):
        a=argparse.Namespace(agent="fixture",cwd=str(self.root),notify=False,events=m.DEFAULT_EVENTS)
        settled=m.new_task(a,"native"); m.event(settled,"process_succeeded")
        claimed=m.new_task(a,"native"); m.event(claimed,"process_succeeded")
        uncertain=m.new_task(a,"native"); m.event(uncertain,"process_succeeded")
        active=m.new_task(a,"native")
        queued=self.task(); m.event(queued,"turn_completed")
        with m.connection() as db:
            db.execute("UPDATE tasks SET ended='2000-01-01T00:00:00+00:00' WHERE id IN (?,?,?,?)",(settled,claimed,uncertain,queued))
            db.execute("UPDATE events SET delivery='claimed' WHERE task_id=?",(claimed,))
            db.execute("UPDATE events SET delivery='delivery-unknown' WHERE task_id=?",(uncertain,))
        before=m.DB.read_bytes()
        result=[]
        with patch.object(m,"emit",side_effect=result.append):
            self.assertEqual(m.history_plan(argparse.Namespace(days=90)),0)
        self.assertEqual(result[0]["eligible_tasks"],1)
        self.assertEqual(result[0]["eligible_events"],1)
        self.assertEqual(result[0]["excluded_active_tasks"],1)
        self.assertEqual(result[0]["excluded_unsettled_tasks"],2)
        self.assertEqual(result[0]["excluded_queue_tasks"],1)
        self.assertEqual(m.DB.read_bytes(),before)

    def test_status_distinguishes_terminal_and_unsettled_delivery(self):
        tid=self.task()
        m.event(tid,"turn_completed")
        with m.connection() as db:
            db.execute("UPDATE events SET delivery='claimed' WHERE task_id=?",(tid,))
        output=[]
        with patch.object(m,"emit",side_effect=output.append):
            m.status(argparse.Namespace(id=tid,limit=30,active=False,monitored=False))
        self.assertEqual(output[0][0]["state"],"turn_completed")
        self.assertTrue(output[0][0]["delivery_pending_or_unknown"])

    def test_recovery_cycle_empty_preview_does_not_create_db(self):
        output=[]
        with patch.object(m,"emit",side_effect=output.append):
            self.assertEqual(m.recovery_cycle(argparse.Namespace(apply=False,limit=2,parallel=2,watch_timeout=90)),0)
        self.assertEqual(output,[{"mode":"preview","queued":[],"scoped":[]}])
        self.assertFalse(m.DB.exists())

    def test_recovery_cycle_bounds_refuse_before_access(self):
        for limit,parallel,timeout in ((5,2,90),(2,3,90),(2,2,121),(0,1,1)):
            with patch.object(m,"queue_recovery_plan") as plan:
                with self.assertRaises(ValueError):
                    m.recovery_cycle(argparse.Namespace(apply=True,limit=limit,parallel=parallel,watch_timeout=timeout))
                plan.assert_not_called()

    def test_recovery_cycle_preview_preserves_db_and_never_applies(self):
        self.task()
        before=m.DB.read_bytes()
        output=[]
        with patch.object(m,"emit",side_effect=output.append),patch.object(m,"apply_queue_recovery") as apply,patch.object(m,"event") as event:
            self.assertEqual(m.recovery_cycle(argparse.Namespace(apply=False,limit=2,parallel=2,watch_timeout=90)),0)
            apply.assert_not_called(); event.assert_not_called()
        self.assertEqual(output[0]["queued"][0]["decision"],"recoverable")
        self.assertEqual(m.DB.read_bytes(),before)

    def test_recovery_cycle_apply_only_observes_acknowledged_tasks(self):
        tid=self.task()
        output=[]
        def watcher(*args,**kwargs):
            self.assertEqual(args[0][3:],["queue-watch",tid,"--watch-timeout","5"])
            m.event(tid,"turn_completed")
            return subprocess.CompletedProcess([],0)
        with patch.object(m,"run_contained_watcher",side_effect=watcher) as run,patch.object(m,"emit",side_effect=output.append):
            self.assertEqual(m.recovery_cycle(argparse.Namespace(apply=True,limit=2,parallel=2,watch_timeout=5)),0)
        self.assertEqual(run.call_count,1)
        self.assertTrue(output[0]["queued_results"][0]["ended"])

    def test_recovery_cycle_scoped_inventory_and_guarded_claim(self):
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.DEFAULT_EVENTS)
        tid=m.new_task(a,"native",scoped=True)
        with m.connection() as db:
            db.execute("UPDATE tasks SET pid=12345,creation='fixture-child' WHERE id=?",(tid,))
            db.execute("INSERT INTO native_events VALUES(?,?,?,?,?,?)",("fixture", "1","turn_completed",m.utc(),"suppressed-owner",1))
            db.execute("INSERT INTO scoped_observer_events VALUES(?,?,?,?)",("fixture","1","turn_completed",tid))
        out=[]
        with patch.object(m,"queue_worker_state",return_value="unknown"),patch.object(m,"emit",side_effect=out.append):
            self.assertEqual(m.recovery_cycle(argparse.Namespace(apply=True,limit=2,parallel=2,watch_timeout=5)),0)
        self.assertEqual(out[-1]["scoped"][0]["decision"],"owner_unknown")
        self.assertIsNone(self.row(tid)["ended"])
        with patch.object(m,"queue_worker_state",return_value="gone"),patch.object(m,"emit",side_effect=out.append):
            self.assertEqual(m.recovery_cycle(argparse.Namespace(apply=True,limit=2,parallel=2,watch_timeout=5)),0)
        self.assertEqual(self.row(tid)["state"],"monitor_interrupted")
        self.assertTrue(out[-1]["scoped_results"][0]["claimed_interruption"])
        with m.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE task_id=?",(tid,)).fetchone()[0],1)

if __name__=="__main__":
    unittest.main()
