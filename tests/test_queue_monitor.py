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
        with patch.object(m,"process_matches",return_value=True), m.connection() as db:
            db.execute("UPDATE tasks SET worker_pid=?,worker_creation='fixture' WHERE id=?",(os.getpid()+1000,tid))
        with patch.object(m,"process_matches",return_value=True):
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
                              session="fixture-session",record=RECORD,file=str(prompt),watch_timeout=5,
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
                              session="fixture-session",record=RECORD,file=str(prompt),watch_timeout=5,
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
                              session="fixture-session",record=RECORD,file=str(prompt),watch_timeout=5,
                              timeout=9,auth_policy="fail",permission_policy=None)
        ack=json.dumps({"action":"prompt_queued","acpxRecordId":RECORD,"requestId":REQUEST})
        side=[subprocess.CompletedProcess([],0,RECORD+"\n",""),subprocess.CompletedProcess([],0,ack,"")]
        output=[]
        with patch.object(m,"acpx_queue_command",return_value=["node","acpx","--cwd",str(self.root)]), \
             patch.object(m.subprocess,"run",side_effect=side) as run, \
             patch.object(m,"queue_save_ack",side_effect=sqlite3.OperationalError("fixture")), \
             patch.object(m.subprocess,"Popen") as spawn, patch.object(m,"emit",side_effect=lambda value,*args: output.append(value)):
            self.assertEqual(m.queue_register(a),1)
            self.assertEqual(run.call_args_list[1].kwargs["timeout"],69)
            spawn.assert_not_called()
        receipt=next(v for v in output if v.get("state")=="acknowledged_persistence_failed")
        self.assertEqual(receipt["record_id"],RECORD)
        self.assertEqual(receipt["request_id"],REQUEST)
        self.assertEqual(receipt["state"],"acknowledged_persistence_failed")
        tid=receipt["task_id"]
        self.assertIsNone(self.row(tid)["ended"])
        with patch.object(m,"process_matches",return_value=False):
            m.queue_save_ack(tid,RECORD,REQUEST,recovery=True)
            with self.assertRaises(ValueError):
                m.queue_save_ack(tid,RECORD,"wrong-request",recovery=True)
        code="print("+repr(json.dumps(observed()))+")"
        with patch.object(m,"acpx_queue_command",return_value=[sys.executable,"-c",code]):
            self.assertEqual(m.queue_watch(argparse.Namespace(id=tid,watch_timeout=5)),0)
        self.assertEqual(self.row(tid)["state"],"turn_completed")

    def test_unacknowledged_task_cannot_be_claimed(self):
        a=argparse.Namespace(agent="claude",cwd=str(self.root),notify=False,events=m.QUEUE_EVENTS)
        tid=m.new_task(a,"acpx-queue",(RECORD,"fixture-session"))
        with self.assertRaises(ValueError): m.queue_claim(tid)
        with self.assertRaises(ValueError): m.queue_save_ack(tid,"foreign",REQUEST,recovery=True)
        with patch.object(m,"process_matches",return_value=True):
            with self.assertRaises(ValueError): m.queue_save_ack(tid,RECORD,REQUEST,recovery=True)

if __name__=="__main__":
    unittest.main()
