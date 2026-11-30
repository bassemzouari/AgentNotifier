"""Real Windows containment tests; no AI process or credentials involved."""
from contextlib import closing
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
spec=importlib.util.spec_from_file_location("containment_fixture",SCRIPT)
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

# Fixture workers are short-lived even if the containment implementation fails.
# The test holds exact process handles, never terminates unrelated processes.
LOAD="""
import importlib.util,sys
from pathlib import Path
script=Path(sys.argv[1])
sys.path.insert(0,str(script.parent))
spec=importlib.util.spec_from_file_location("fixture",script)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
"""
WORKER=LOAD+"""
import json,os,subprocess,time
ready=Path(sys.argv[2]);gate=Path(sys.argv[3])
child=subprocess.Popen([sys.executable,"-c","import time;time.sleep(20)"],
    stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
with m.Handle(os.getpid()) as parent,m.Handle(child.pid) as grandchild:
    data=[[os.getpid(),parent.creation],[child.pid,grandchild.creation]]
    temp=ready.with_suffix(".tmp");temp.write_text(json.dumps(data));temp.replace(ready)
deadline=time.monotonic()+20
while not gate.exists() and time.monotonic()<deadline:time.sleep(.03)
raise SystemExit(7)
"""
SUPERVISOR=LOAD+"""
import os,subprocess
try:
    r=m.run_contained_watcher([sys.executable,"-B","-c",sys.argv[2],
        sys.argv[1],sys.argv[3],sys.argv[4]],env=os.environ.copy(),timeout=float(sys.argv[5]))
    raise SystemExit(r.returncode)
except subprocess.TimeoutExpired:
    raise SystemExit(124)
"""

class ContainmentTests(unittest.TestCase):
    def test_failed_creation_is_not_retried_uncontained(self):
        with tempfile.TemporaryDirectory() as d:
            exe=str(Path(d)/"not-present.exe")
            with self.assertRaises(OSError):
                m.run_contained_watcher([exe],env=os.environ.copy(),timeout=2)

    def test_failed_job_configuration_never_creates_process(self):
        with patch.object(m.K,"SetInformationJobObject",return_value=0), \
             patch.object(m.K,"CreateProcessW") as create:
            with self.assertRaises(OSError):
                m.run_contained_watcher([sys.executable,"-c","raise SystemExit(1)"],
                                        env=os.environ.copy(),timeout=2)
            create.assert_not_called()

    def test_streaming_stdout_and_eof(self):
        code="import sys;print('fixture line',flush=True);print('hidden stderr',file=sys.stderr)"
        with m.contained_process([sys.executable,"-c",code],
                                 env=os.environ.copy(),capture_stdout=True) as (pi,stream):
            self.assertEqual(stream.readline().rstrip(b"\r\n"),b"fixture line")
            self.assertEqual(stream.read(),b"")
            self.assertEqual(m.K.WaitForSingleObject(pi.hProcess,5000),0)

    def test_nested_streaming_job(self):
        code=LOAD+"""
import os
with m.contained_process([sys.executable,"-c","print('nested',flush=True)"],
                         env=os.environ.copy(),capture_stdout=True) as (pi,stream):
    assert stream.readline().strip()==b'nested'
    assert m.K.WaitForSingleObject(pi.hProcess,5000)==0
"""
        result=m.run_contained_watcher([sys.executable,"-B","-c",code,str(SCRIPT)],
                                      env=os.environ.copy(),timeout=15)
        self.assertEqual(result.returncode,0)

    def test_detached_watcher_survives_submitter_then_cleans_on_crash(self):
        # Launch the actual queue_watch function in a detached process, with
        # a synthetic passive subprocess and isolated SQLite state. No AI.
        with tempfile.TemporaryDirectory(prefix="notifier-detached-fixture-") as d:
            root=Path(d);ready=root/"ready.json";gate=root/"exit";watcher=root/"watcher.json"
            env=dict(os.environ,AGENT_NOTIFIER_STATE_DIR=str(root/"state"),
                     AGENT_NOTIFY_MUTE="1",PYTHONDONTWRITEBYTECODE="1")
            for name in ("AGENT_NOTIFY_TASK_ID","AGENT_NOTIFY_OWNER_TASK"):
                env.pop(name,None)
            worker=LOAD+"""
import argparse,os,json
from unittest.mock import patch
ready,gate,tid,code,watcher=sys.argv[2:]
with m.Handle(os.getpid()) as h:
    Path(watcher).write_text(json.dumps([os.getpid(),h.creation]))
a=argparse.Namespace(id=tid,watch_timeout=15,record=None,request_id=None)
with patch.object(m,"acpx_queue_command",return_value=[
    sys.executable,"-B","-c",code,sys.argv[1],ready,gate]):
    raise SystemExit(m.queue_watch(a))
"""
            submit=LOAD+"""
import argparse,json,os,subprocess
ready,gate,watcher,worker,code=sys.argv[2:]
a=argparse.Namespace(agent="claude",cwd=str(Path(ready).parent),notify=False,events=m.QUEUE_EVENTS)
tid=m.new_task(a,"acpx-queue",("fixture-record","fixture-session"))
m.queue_save_ack(tid,"fixture-record","fixture-request")
p=subprocess.Popen([sys.executable,"-B","-c",worker,sys.argv[1],ready,gate,tid,code,watcher],
    stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
    creationflags=subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP)
print(json.dumps({"task":tid,"pid":p.pid}))
"""
            p=subprocess.run([sys.executable,"-B","-c",submit,str(SCRIPT),str(ready),str(gate),
                              str(watcher),worker,WORKER],env=env,capture_output=True,text=True,timeout=10)
            self.assertEqual(p.returncode,0,p.stderr)
            receipt=json.loads(p.stdout)
            handles=[]
            watcher_handle=None
            try:
                deadline=time.monotonic()+8
                while (not ready.exists() or not watcher.exists()) and time.monotonic()<deadline:
                    time.sleep(.03)
                self.assertTrue(ready.exists() and watcher.exists())
                pid,creation=json.loads(watcher.read_text())
                self.assertEqual(pid,receipt["pid"])
                watcher_handle=m.Handle(pid)
                self.assertEqual(watcher_handle.creation,creation)
                self.assertTrue(watcher_handle.running())
                for pid,creation in json.loads(ready.read_text()):
                    h=m.Handle(pid);handles.append(h)
                    self.assertEqual(h.creation,creation)
                    self.assertTrue(h.running())
                # Exact fixture identity verified above. Open a termination
                # handle, and recheck creation to avoid killing a reused PID.
                terminate=m.K.OpenProcess(0x1001,False,receipt["pid"])
                self.assertTrue(terminate)
                try:
                    times=[m.W.FILETIME() for _ in range(4)]
                    self.assertTrue(m.K.GetProcessTimes(terminate,*(m.C.byref(t) for t in times)))
                    actual=str((times[0].dwHighDateTime<<32)|times[0].dwLowDateTime)
                    self.assertEqual(actual,watcher_handle.creation)
                    m.K.TerminateProcess.argtypes=[m.W.HANDLE,m.W.UINT]
                    m.K.TerminateProcess.restype=m.W.BOOL
                    self.assertTrue(m.K.TerminateProcess(terminate,1))
                finally:m.K.CloseHandle(terminate)
                self.assertEqual(m.K.WaitForSingleObject(watcher_handle.h,5000),0)
                for h in handles:
                    self.assertEqual(m.K.WaitForSingleObject(h.h,5000),0)
                import sqlite3
                with closing(sqlite3.connect(root/"state/tasks.sqlite3")) as db:
                    self.assertIsNone(db.execute("SELECT ended FROM tasks WHERE id=?",(receipt["task"],)).fetchone()[0])
                    self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0],0)
            finally:
                gate.touch()
                if watcher_handle is not None:
                    watcher_handle.close()
                for h in handles:h.close()

    def test_normal_exit_cleans_lingering_descendant(self):
        self.exercise("normal")

    def test_timeout_cleans_process_tree(self):
        self.exercise("timeout")

    def test_supervisor_crash_cleans_process_tree(self):
        self.exercise("crash")

    def exercise(self,mode):
        with tempfile.TemporaryDirectory(prefix="notifier-job-test-") as d:
            ready=Path(d)/"ready file.json";gate=Path(d)/"exit file"
            options=dict(stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            sibling=subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"],**options)
            supervisor=None
            handles=[]
            try:
                supervisor=subprocess.Popen([sys.executable,"-B","-c",SUPERVISOR,str(SCRIPT),
                    WORKER,str(ready),str(gate),"8" if mode=="timeout" else "16"],**options)
                deadline=time.monotonic()+6
                while not ready.exists() and supervisor.poll() is None and time.monotonic()<deadline:
                    time.sleep(.03)
                self.assertTrue(ready.exists(),f"fixture did not start, supervisor={supervisor.poll()}")
                for pid,creation in json.loads(ready.read_text()):
                    h=m.Handle(pid);handles.append(h)
                    self.assertEqual(h.creation,creation)
                    self.assertTrue(h.running())
                self.assertIsNone(sibling.poll())
                if mode=="normal":
                    gate.touch()
                    self.assertEqual(supervisor.wait(timeout=10),7)
                elif mode=="timeout":
                    self.assertEqual(supervisor.wait(timeout=12),124)
                else:
                    supervisor.terminate()
                    supervisor.wait(timeout=5)
                for h in handles:
                    self.assertEqual(m.K.WaitForSingleObject(h.h,5000),0,"contained process survived")
                self.assertIsNone(sibling.poll(),"unrelated sibling was affected")
            finally:
                gate.touch()
                if supervisor is not None and supervisor.poll() is None:
                    supervisor.terminate();supervisor.wait(timeout=5)
                for h in handles:
                    h.close()
                if sibling.poll() is None:
                    sibling.terminate();sibling.wait(timeout=5)
