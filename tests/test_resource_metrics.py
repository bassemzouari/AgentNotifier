"""Optional root-process receipt acceptance; isolated state, no AI calls."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT=Path(__file__).resolve().parents[1]/"bin/agent-notify.py"
sys.path.insert(0,str(SCRIPT.parent))
spec=importlib.util.spec_from_file_location("metrics_fixture",SCRIPT)
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class ResourceMetricsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="notifier-metrics-")
        self.addCleanup(self.tmp.cleanup)
        self.env=dict(os.environ,AGENT_NOTIFIER_STATE_DIR=self.tmp.name,AGENT_NOTIFY_MUTE="1")
    def invoke(self,code,metrics=True,headless=True):
        args=[sys.executable,"-B",str(SCRIPT),"run","--agent","fixture","--cwd",self.tmp.name,"--mute"]
        if headless:args.append("--headless")
        if metrics:args.append("--resource-metrics")
        return subprocess.run([*args,"--","-c",code],env=self.env,capture_output=True,text=True,timeout=20)
    def receipts(self,p):return [json.loads(line) for line in p.stderr.splitlines() if line.startswith("{")]
    def test_native_allocated_peak_and_identity(self):
        p=self.invoke("b=bytearray(32*1048576);b[-1]=1")
        self.assertEqual(p.returncode,0,p.stderr)
        first,last=self.receipts(p)
        self.assertEqual(first["task_id"],last["task_id"])
        self.assertEqual(last["state"],"process_succeeded")
        x=last["resource_metrics"]
        self.assertEqual((x["status"],x["scope"],x["method"]),("observed","root-process-only","win-native-peak"))
        self.assertGreaterEqual(x["peak_working_set_bytes"],32*1048576)
        self.assertGreaterEqual(x["peak_process_commit_bytes"],32*1048576)
        q=subprocess.run([sys.executable,"-B",str(SCRIPT),"status","--id",first["task_id"]],env=self.env,capture_output=True,text=True,timeout=10)
        self.assertEqual(q.returncode,0)
        row=json.loads(q.stdout)[0]
        self.assertEqual(row["exit_code"],0)
        self.assertNotIn("resource_metrics",row) # opt-in receipt, no DB migration
    def test_default_receipt_unchanged(self):
        p=self.invoke("pass",metrics=False)
        self.assertEqual(p.returncode,0)
        self.assertEqual(set(self.receipts(p)[-1]),{"task_id","exit_code","effective_exit_code","state","agent_outcome","output_forwarding_failed"})
    def test_failure_retains_exit_code(self):
        p=self.invoke("raise SystemExit(7)")
        self.assertEqual(p.returncode,7)
        x=self.receipts(p)[-1]
        self.assertEqual((x["exit_code"],x["state"]),(7,"process_failed"))
        self.assertIn(x["resource_metrics"]["status"],("observed","unknown"))
    def test_requires_headless_before_registration(self):
        p=self.invoke("pass",headless=False)
        self.assertEqual(p.returncode,1)
        self.assertFalse(any("task_id" in x for x in self.receipts(p)))
        self.assertFalse((Path(self.tmp.name)/"tasks.sqlite3").exists())
    def test_missing_handle_is_unknown(self):
        x=m.root_resource_metrics(argparse.Namespace(returncode=0))
        self.assertEqual(x["status"],"unknown")
        self.assertNotIn("peak_working_set_bytes",x)
    def test_live_handle_not_measured(self):
        self.assertEqual(m.root_resource_metrics(argparse.Namespace(returncode=None))["reason"],"process_not_finished")
    def test_query_exception_is_sanitized(self):
        with patch.object(m.C,"WinDLL",side_effect=OSError("private diagnostic detail")):
            x=m.root_resource_metrics(argparse.Namespace(returncode=0,_handle=1))
        self.assertEqual(x["status"],"unknown")
        self.assertNotIn("private diagnostic",str(x))
    def test_provider_failure_effective_exit_preserved(self):
        import contextlib, io
        from unittest.mock import patch
        a=argparse.Namespace(agent="claude",mode="acpx",cwd=self.tmp.name,notify=False,
            events=m.DEFAULT_EVENTS,headless=True,structured=True,turn_hooks=False,next_turn=False,
            forward_output=False,resource_metrics=True,args=["--","claude","exec"])
        stream=io.StringIO()
        # Real owned process, deterministic substitute for structured result.
        def failed(p,a,tid):
            p.wait(timeout=10)
            return 0,"agent_failed",False
        with patch.object(m,"DB",Path(self.tmp.name)/"tasks.sqlite3"), \
             patch.object(m.native,"DB",Path(self.tmp.name)/"tasks.sqlite3"), \
             patch.object(m,"command",return_value=[sys.executable,"-c","pass"]), \
             patch.object(m,"structured_result",side_effect=failed), \
             contextlib.redirect_stderr(stream):
            self.assertEqual(m.run(a),1)
        receipt=json.loads(stream.getvalue().splitlines()[-1])
        self.assertEqual(receipt["exit_code"],0)
        self.assertEqual(receipt["effective_exit_code"],1)
        self.assertEqual(receipt["agent_outcome"],"agent_failed")
        self.assertEqual(receipt["state"],"agent_failed")
        self.assertIn(receipt["resource_metrics"]["status"],("observed","unknown"))

    def test_interrupt_in_optional_query_preserves_completed_outcome(self):
        import contextlib, io
        a=argparse.Namespace(agent="fixture",mode="native",cwd=self.tmp.name,notify=False,
            events=m.DEFAULT_EVENTS,headless=True,structured=False,turn_hooks=False,next_turn=False,
            forward_output=False,resource_metrics=True,args=["--","-c","raise SystemExit(7)"])
        stream=io.StringIO()
        with patch.object(m,"DB",Path(self.tmp.name)/"tasks.sqlite3"), \
             patch.object(m.native,"DB",Path(self.tmp.name)/"tasks.sqlite3"), \
             patch.object(m.C,"WinDLL",side_effect=KeyboardInterrupt), \
             contextlib.redirect_stderr(stream):
            self.assertEqual(m.run(a),7)
            receipt=json.loads(stream.getvalue().splitlines()[-1])
            with m.connection() as db:
                kinds=[x[0] for x in db.execute("SELECT kind FROM events WHERE task_id=?",(receipt["task_id"],))]
        self.assertEqual(receipt["state"],"process_failed")
        self.assertEqual(receipt["exit_code"],7)
        self.assertEqual(receipt["effective_exit_code"],7)
        self.assertEqual(receipt["resource_metrics"]["status"],"unknown")
        self.assertEqual(kinds,["process_failed"])

    def test_nonzero_process_precedence_with_provider_failure(self):
        import contextlib, io
        a=argparse.Namespace(agent="claude",mode="acpx",cwd=self.tmp.name,notify=False,
            events=m.DEFAULT_EVENTS,headless=True,structured=True,turn_hooks=False,next_turn=False,
            forward_output=False,resource_metrics=True,args=["--","claude","exec"])
        stream=io.StringIO()
        def failed(p,a,tid):
            return p.wait(timeout=10),"agent_failed",False
        with patch.object(m,"DB",Path(self.tmp.name)/"tasks.sqlite3"), \
             patch.object(m.native,"DB",Path(self.tmp.name)/"tasks.sqlite3"), \
             patch.object(m,"command",return_value=[sys.executable,"-c","raise SystemExit(7)"]), \
             patch.object(m,"structured_result",side_effect=failed), \
             contextlib.redirect_stderr(stream):
            self.assertEqual(m.run(a),7)
        receipt=json.loads(stream.getvalue().splitlines()[-1])
        self.assertEqual((receipt["exit_code"],receipt["effective_exit_code"],receipt["state"]),(7,7,"process_failed"))
        self.assertEqual(receipt["agent_outcome"],"agent_failed")
        self.assertIn(receipt["resource_metrics"]["status"],("observed","unknown"))

    def test_interrupt_at_receipt_boundary_preserves_outcome(self):
        import contextlib, io
        a=argparse.Namespace(agent="fixture",mode="native",cwd=self.tmp.name,notify=False,
            events=m.DEFAULT_EVENTS,headless=True,structured=False,turn_hooks=False,next_turn=False,
            forward_output=False,resource_metrics=True,args=["--","-c","raise SystemExit(7)"])
        stream=io.StringIO()
        with patch.object(m,"DB",Path(self.tmp.name)/"tasks.sqlite3"), \
             patch.object(m.native,"DB",Path(self.tmp.name)/"tasks.sqlite3"), \
             patch.object(m,"resource_receipt",side_effect=KeyboardInterrupt), \
             contextlib.redirect_stderr(stream):
            self.assertEqual(m.run(a),7)
            receipt=json.loads(stream.getvalue().splitlines()[-1])
            with m.connection() as db:
                kinds=[x[0] for x in db.execute("SELECT kind FROM events WHERE task_id=?",(receipt["task_id"],))]
        self.assertEqual((receipt["exit_code"],receipt["effective_exit_code"],receipt["state"]),(7,7,"process_failed"))
        self.assertEqual(receipt["resource_metrics"]["status"],"unknown")
        self.assertEqual(kinds,["process_failed"])

    def test_exact_retained_handle_not_pid(self):
        calls=[]
        def query(handle,pointer,size):
            calls.append(handle)
            counters=m.C.cast(pointer,m.C.POINTER(m.RootMemoryCounters)).contents
            self.assertEqual(counters.cb,size)
            counters.PeakWorkingSetSize=12345678
            counters.PeakPagefileUsage=23456789
            return 1
        with patch.object(m.C,"WinDLL",return_value=argparse.Namespace(GetProcessMemoryInfo=query)):
            x=m.root_resource_metrics(argparse.Namespace(returncode=0,pid=100,_handle=900))
        self.assertEqual(calls,[900])
        self.assertEqual(x["peak_working_set_bytes"],12345678)
        self.assertEqual(x["peak_process_commit_bytes"],23456789)

    def check_recovery_without_optional_call(self,exc,expected_code,expected_state):
        import contextlib, io
        a=argparse.Namespace(agent="fixture",mode="native",cwd=self.tmp.name,notify=False,
            events=m.DEFAULT_EVENTS,headless=True,structured=False,turn_hooks=False,next_turn=False,
            forward_output=False,resource_metrics=True,args=["--","-c","pass"])
        stream=io.StringIO()
        with patch.object(m,"DB",Path(self.tmp.name)/"tasks.sqlite3"), \
             patch.object(m.native,"DB",Path(self.tmp.name)/"tasks.sqlite3"), \
             patch.object(m,"command",side_effect=exc), \
             patch.object(m,"resource_receipt",side_effect=RuntimeError("optional helper unavailable")) as optional, \
             contextlib.redirect_stderr(stream):
            self.assertEqual(m.run(a),expected_code)
            optional.assert_not_called()
            receipt=json.loads(stream.getvalue().splitlines()[-1])
            with m.connection() as db:
                row=db.execute("SELECT state,ended FROM tasks WHERE id=?",(receipt["task_id"],)).fetchone()
        self.assertEqual(receipt["state"],expected_state)
        self.assertEqual(receipt["resource_metrics"]["status"],"unknown")
        self.assertFalse(receipt["retry_automatically"])
        self.assertFalse(receipt["child_running"])
        self.assertEqual(row["state"],expected_state)
        self.assertIsNotNone(row["ended"])

    def test_interruption_handler_does_not_call_optional_helper(self):
        self.check_recovery_without_optional_call(KeyboardInterrupt(),130,"monitor_interrupted")

    def test_launch_failure_handler_does_not_call_optional_helper(self):
        self.check_recovery_without_optional_call(OSError(5,"private detail"),1,"infrastructure_failure")

    def test_opt_out_and_incomplete(self):
        self.assertEqual(m.resource_receipt(argparse.Namespace()),{})
        x=m.resource_receipt(argparse.Namespace(resource_metrics=True))
        self.assertEqual(x["resource_metrics"]["status"],"unknown")

if __name__=="__main__":unittest.main(verbosity=2)
