"""Isolated Windows owned-job acceptance. No agent calls or user state."""
from contextlib import ExitStack
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPT=Path(__file__).resolve().parents[1]/"bin/agent-notify.py"
sys.path.insert(0,str(SCRIPT.parent))
spec=importlib.util.spec_from_file_location("owned_fixture",SCRIPT)
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

WORKER=r"""
import json,os,pathlib,subprocess,sys,time
ready,gate=map(pathlib.Path,sys.argv[1:])
# Descendant deliberately outlives root and retains inherited stdout/stderr.
p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(20)"])
print("owned-stdout",flush=True)
print("owned-stderr",file=sys.stderr,flush=True)
data={"root":os.getpid(),"descendant":p.pid,"cwd":os.getcwd(),
      "stdin_eof":sys.stdin.read()==""}
tmp=ready.with_suffix(".tmp")
tmp.write_text(json.dumps(data),encoding="utf-8")
tmp.replace(ready)
deadline=time.monotonic()+15
while not gate.exists() and time.monotonic()<deadline:time.sleep(.03)
raise SystemExit(7)
"""

class OwnedTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="notifier-owned-")
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.state=self.root/"state"
        self.env=dict(os.environ,AGENT_NOTIFIER_STATE_DIR=str(self.state),
                      AGENT_NOTIFY_MUTE="1",PYTHONDONTWRITEBYTECODE="1")
        self.options=dict(env=self.env,stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                          encoding="utf-8",errors="replace",creationflags=subprocess.CREATE_NO_WINDOW)
        self.ready=self.root/"ready.json"
        self.gate=self.root/"gate"
    def call(self,*args):
        return subprocess.run([sys.executable,"-B",str(SCRIPT),*args],
                              timeout=15,**self.options)
    def row(self,tid):
        p=self.call("status","--id",tid)
        self.assertEqual(p.returncode,0,p.stderr)
        return json.loads(p.stdout)[0]
    def wait_ready(self,p):
        deadline=time.monotonic()+8
        while not self.ready.exists() and p.poll() is None and time.monotonic()<deadline:
            time.sleep(.025)
        self.assertTrue(self.ready.exists(),"fixture did not start")
        return json.loads(self.ready.read_text(encoding="utf-8"))
    def start(self,inject_cleanup_error=False):
        if inject_cleanup_error:
            loader=("import importlib.util,sys,pathlib;"
                    "p=pathlib.Path(sys.argv.pop(1));sys.path.insert(0,str(p.parent));"
                    "s=importlib.util.spec_from_file_location('fixture',p);"
                    "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
                    "m.stop_owned_job=lambda job: (_ for _ in ()).throw(OSError('fixture cleanup query'));"
                    "sys.exit(m.main())")
            prefix=[sys.executable,"-B","-c",loader,str(SCRIPT)]
        else:
            prefix=[sys.executable,"-B",str(SCRIPT)]
        p=subprocess.Popen([*prefix,"run-owned","--agent","fixture",
            "--cwd",str(self.root),"--mute","--","-c",WORKER,str(self.ready),str(self.gate)],
            **self.options)
        self.addCleanup(self.finish,p)
        return p
    def finish(self,p):
        self.gate.touch()
        try:p.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate(timeout=25)
    def launch(self,stack,**kwargs):
        p=self.start(**kwargs)
        data=self.wait_ready(p)
        root=stack.enter_context(m.Handle(data["root"]))
        descendant=stack.enter_context(m.Handle(data["descendant"]))
        self.assertTrue(root.running() and descendant.running())
        # Windows may expose the same directory through an 8.3 alias.
        self.assertTrue(Path(data["cwd"]).samefile(self.root))
        self.assertTrue(data["stdin_eof"])
        # Registration can race the fixture-ready file. Observe task identity.
        deadline=time.monotonic()+5
        row=None
        while time.monotonic()<deadline:
            q=self.call("status","--active")
            rows=json.loads(q.stdout) if q.returncode==0 else []
            row=next((x for x in rows if x["pid"]==data["root"]),None)
            if row:break
            time.sleep(.03)
        self.assertIsNotNone(row)
        self.assertEqual(row["creation"],root.creation)
        self.assertEqual(row["mode"],"owned")
        self.assertEqual(row["worker_pid"],p.pid)
        self.assertEqual(row["state"],"running")
        return p,row["id"],root,descendant
    def assert_gone(self,*handles):
        for h in handles:
            self.assertEqual(m.K.WaitForSingleObject(h.h,5000),0)
    def test_normal_exit_cleans_lingering_descendant_and_preserves_output(self):
        with ExitStack() as stack:
            p,tid,root,child=self.launch(stack)
            self.gate.touch()
            out,err=p.communicate(timeout=12)
            self.assertEqual(p.returncode,7,err)
            self.assertIn("owned-stdout",out)
            self.assertIn("owned-stderr",err)
            receipt=json.loads(err.splitlines()[-1])
            self.assertEqual(receipt["exit_code"],7)
            self.assertTrue(receipt["tree_cleanup_verified"])
            self.assertFalse(receipt["force_termination_issued"])
            self.assert_gone(root,child)
            row=self.row(tid)
            self.assertEqual(row["state"],"process_failed")
            self.assertEqual(len(row["events"]),1)
    def test_force_cancel_is_scoped_idempotent_and_observed(self):
        with ExitStack() as stack:
            p,tid,root,child=self.launch(stack)
            sibling=subprocess.Popen([sys.executable,"-c","import time;time.sleep(20)"],
                                    stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                before=self.row(tid)
                preview=self.call("cancel-owned",tid)
                self.assertEqual(preview.returncode,0,preview.stderr)
                self.assertEqual(json.loads(preview.stdout)["decision"],"eligible")
                after=self.row(tid)
                self.assertEqual(after["state"],before["state"])
                self.assertIsNone(after["ended"])
                self.assertTrue(root.running() and child.running())
                # Multiple clients may race. Only the owner can terminate.
                cmds=[subprocess.Popen([sys.executable,"-B",str(SCRIPT),"cancel-owned",tid,"--force"],
                                       **self.options) for _ in range(2)]
                decisions=[]
                for c in cmds:
                    stdout,stderr=c.communicate(timeout=15)
                    receipt=json.loads(stdout)
                    self.assertFalse(receipt["termination_confirmed"])
                    decisions.append(receipt["decision"])
                self.assertEqual(decisions.count("requested"),1)
                self.assertTrue(set(decisions)<={"requested","already_requested","settled","child_not_verified"})
                out,err=p.communicate(timeout=12)
                self.assertEqual(p.returncode,130,err)
                receipt=json.loads(err.splitlines()[-1])
                self.assertEqual(receipt["state"],"cancelled")
                self.assertEqual(receipt["exit_code"],130)
                self.assertTrue(receipt["tree_cleanup_verified"])
                self.assertTrue(receipt["force_termination_issued"])
                self.assert_gone(root,child)
                self.assertIsNone(sibling.poll())
                row=self.row(tid)
                self.assertEqual(row["state"],"cancelled")
                self.assertEqual([x["kind"] for x in row["events"]],["cancelled"])
                self.assertEqual(self.call("cancel-owned",tid,"--force").returncode,2)
            finally:
                if sibling.poll() is None:sibling.terminate()
                sibling.wait(timeout=10)
    def test_supervisor_exit_kills_job_without_inventing_terminal_record(self):
        with ExitStack() as stack:
            p,tid,root,child=self.launch(stack)
            p.terminate() # Exact test-owned supervisor handle.
            p.communicate(timeout=12)
            self.assert_gone(root,child)
            row=self.row(tid)
            self.assertIsNone(row["ended"])
            self.assertEqual(row["events"],[])
            self.assertEqual(row["worker_identity_state"],"gone")
            self.assertEqual(row["child_identity_state"],"gone")
            self.assertEqual(self.call("cancel-owned",tid,"--force").returncode,2)
    def test_cleanup_query_failure_leaves_unknown_task_and_closes_job(self):
        with ExitStack() as stack:
            p,tid,root,child=self.launch(stack,inject_cleanup_error=True)
            self.gate.touch()
            out,err=p.communicate(timeout=12)
            self.assertEqual(p.returncode,1,err)
            receipt=json.loads(err.splitlines()[-1])
            self.assertEqual(receipt["state"],"monitor_interrupted")
            self.assertEqual(receipt["exit_code"],7)
            self.assertFalse(receipt["tree_cleanup_verified"])
            self.assertFalse(receipt["retry_automatically"])
            self.assertEqual(receipt["launch_observation"],"created")
            self.assert_gone(root,child)
            row=self.row(tid)
            self.assertIsNone(row["ended"])
            self.assertEqual([x["kind"] for x in row["events"]],["monitor_interrupted:owned"])

    def test_unowned_and_unknown_are_refused(self):
        p=self.call("cancel-owned","0"*32,"--force")
        self.assertEqual(p.returncode,2)
        self.assertFalse(self.state.exists())
        # Ordinary wrapper must never be treated as a job owner.
        p=subprocess.Popen([sys.executable,"-B",str(SCRIPT),"run","--agent","fixture",
            "--cwd",str(self.root),"--headless","--mute","--","-c",
            "import time;time.sleep(3)"],**self.options)
        self.addCleanup(self.finish,p)
        tid=json.loads(p.stderr.readline())["task_id"]
        q=self.call("cancel-owned",tid,"--force")
        self.assertEqual(q.returncode,2,q.stderr)
        self.assertEqual(json.loads(q.stdout)["decision"],"not_owned")
        self.assertIsNone(p.poll())
        p.communicate(timeout=10)
        self.assertEqual(p.returncode,0)
    def test_attach_refused_for_owned_job(self):
        with ExitStack() as stack:
            p,tid,root,child=self.launch(stack)
            row=self.row(tid)
            q=self.call("attach","--agent","fixture","--cwd",str(self.root),
                        "--pid",str(row["pid"]),"--creation",row["creation"],
                        "--image",Path(root.image).name,"--mute")
            self.assertNotEqual(q.returncode,0)
            self.assertEqual(self.row(tid)["mode"],"owned")
            self.assertTrue(root.running() and child.running())
            self.gate.touch()
            p.communicate(timeout=10)
    def test_job_configuration_failure_does_not_create_process(self):
        with patch.object(m.K,"SetInformationJobObject",return_value=0), \
             patch.object(m.K,"CreateProcessW") as create:
            with self.assertRaises(OSError):
                with m.contained_process([sys.executable,"-c","pass"],env=self.env,
                     cwd=str(self.root),inherit_output=True,expose_job=True):
                    self.fail("unexpected launch")
            create.assert_not_called()
    def test_console_output_is_refused_before_launch_or_registration(self):
        with patch.object(m.K,"GetConsoleMode",return_value=1), \
             patch.object(m,"new_task") as register, \
             patch.object(m,"contained_process") as launch:
            import argparse
            a=argparse.Namespace(agent="fixture",cwd=str(self.root),notify=False,
                                 events=m.DEFAULT_EVENTS,args=["--","-c","pass"])
            with self.assertRaises(m.InvocationError) as error:
                m.run_owned(a)
            self.assertEqual(error.exception.code,"owned_output_requires_redirection")
            register.assert_not_called()
            launch.assert_not_called()

    def test_unverified_owner_or_child_is_not_cancel_eligible(self):
        row={"mode":"owned","state":"running","ended":None,"worker_pid":111,
             "worker_creation":"worker","pid":222,"creation":"child"}
        for states,decision in ((["unknown"],"owner_not_verified"),
                                (["gone"],"owner_not_verified"),
                                (["live","unknown"],"child_not_verified"),
                                (["live","gone"],"child_not_verified")):
            with self.subTest(states=states),patch.object(m,"queue_worker_state",side_effect=states):
                self.assertEqual(m.owned_cancel_decision(row),decision)

    def test_cleanup_verification_failure_never_claims_success(self):
        with patch.object(m,"job_active_count",side_effect=OSError("fixture query failed")), \
             patch.object(m.K,"TerminateJobObject") as stop:
            with self.assertRaises(OSError):
                m.stop_owned_job(123)
            stop.assert_not_called()

if __name__=="__main__":
    unittest.main()

