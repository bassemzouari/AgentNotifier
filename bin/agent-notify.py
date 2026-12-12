"""Local default-enabled coding-agent lifecycle monitoring. No prompt/output persistence."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import base64
import queue as thread_queue
import threading
import time
import ctypes as C
from contextlib import contextmanager
from ctypes import wintypes as W
import datetime as dt
import hashlib
import json
import os
import msvcrt
import re
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid
import agent_notify_native as native

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = Path(os.environ.get("AGENT_NOTIFIER_STATE_DIR", str(ROOT / "notification-state"))).resolve()
DB = STATE_DIR / "tasks.sqlite3"
PROCESS_EVENTS = ("process_succeeded", "process_failed", "infrastructure_failure",
                  "execution_timeout", "cancelled", "monitor_interrupted",
                  "agent_failed", "agent_outcome_unknown")
TURN_EVENTS = ("turn_completed", "turn_failed", "turn_stopped",
               "permission_required", "user_input_required", "authentication_required")
EVENTS = PROCESS_EVENTS + TURN_EVENTS
DEFAULT_EVENTS = ",".join(PROCESS_EVENTS)
K = C.WinDLL("kernel32", use_last_error=True)
K.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
K.OpenProcess.restype = W.HANDLE
K.CloseHandle.argtypes = [W.HANDLE]
K.GetProcessTimes.argtypes = [W.HANDLE] + [C.POINTER(W.FILETIME)] * 4
K.GetExitCodeProcess.argtypes = [W.HANDLE, C.POINTER(W.DWORD)]
K.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
K.WaitForSingleObject.restype = W.DWORD
K.QueryFullProcessImageNameW.argtypes = [W.HANDLE,W.DWORD,W.LPWSTR,C.POINTER(W.DWORD)]
K.QueryFullProcessImageNameW.restype = W.BOOL

def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()

def emit(value, stream=sys.stdout):
    print(json.dumps(value, ensure_ascii=True), file=stream, flush=True)

@contextmanager
def connection():
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=15)
    db.row_factory = sqlite3.Row
    db.executescript("""
      CREATE TABLE IF NOT EXISTS tasks(
        id TEXT PRIMARY KEY, agent TEXT NOT NULL, mode TEXT NOT NULL,
        project TEXT NOT NULL, started TEXT NOT NULL, ended TEXT,
        state TEXT NOT NULL, enabled INTEGER NOT NULL, filters TEXT NOT NULL,
        pid INTEGER, creation TEXT, worker_pid INTEGER NOT NULL,
        worker_creation TEXT NOT NULL, exit_code INTEGER
      );
      CREATE TABLE IF NOT EXISTS events(
        task_id TEXT NOT NULL, kind TEXT NOT NULL, observed TEXT NOT NULL,
        delivery TEXT NOT NULL, PRIMARY KEY(task_id,kind)
      );
      CREATE UNIQUE INDEX IF NOT EXISTS one_active_monitor_per_process
        ON tasks(pid,creation) WHERE ended IS NULL AND pid IS NOT NULL AND creation IS NOT NULL;
      CREATE TABLE IF NOT EXISTS run_diagnostics(
        task_id TEXT PRIMARY KEY, stage TEXT NOT NULL, error_type TEXT NOT NULL,
        errno INTEGER, winerror INTEGER
      );
      CREATE TABLE IF NOT EXISTS hook_state(
        task_id TEXT PRIMARY KEY, turn_no INTEGER NOT NULL, next_only INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS cooperative_turns(
        task_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
        phase TEXT NOT NULL, graceful_requested TEXT, graceful_claimed TEXT,
        graceful_ack TEXT, force_requested TEXT, force_claimed TEXT,
        observed_outcome TEXT, provider_outcome TEXT, wire_reason TEXT,
        local_exit INTEGER, cleanup_verified INTEGER NOT NULL DEFAULT 0,
        force_issued INTEGER, control_verified INTEGER NOT NULL DEFAULT 0
      );
      CREATE TABLE IF NOT EXISTS queued_requests(
        task_id TEXT PRIMARY KEY, record_id TEXT NOT NULL, request_id TEXT,
        session_name TEXT NOT NULL, UNIQUE(record_id,request_id)
      );
    """)
    native.schema(db)
    try:
        with db:
            yield db
    finally:
        db.close()

def process_creation(handle):
    """Read identity from the exact process object, including after exit."""
    times = [W.FILETIME() for _ in range(4)]
    if not K.GetProcessTimes(handle, *(C.byref(t) for t in times)):
        raise OSError(C.get_last_error(), "GetProcessTimes")
    return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)


class Handle:
    def __init__(self,pid,*,query_image=True):
        self.h = K.OpenProcess(0x101000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        if not self.h:
            raise OSError(C.get_last_error(), "OpenProcess")
        try:
            self.creation = process_creation(self.h)
            self.image = None
            if query_image:
                buf = C.create_unicode_buffer(32768)
                size = W.DWORD(len(buf))
                if not K.QueryFullProcessImageNameW(self.h, 0, buf, C.byref(size)):
                    raise OSError(C.get_last_error(), "QueryFullProcessImageNameW")
                self.image = buf.value
        except BaseException:
            self.close()
            raise
    def close(self):
        if self.h:
            K.CloseHandle(self.h)
            self.h = None
    def __enter__(self):
        return self
    def __exit__(self,*args):
        self.close()
    def running(self):
        result = K.WaitForSingleObject(self.h, 0)
        if result not in (0,258):
            raise OSError(C.get_last_error(), "WaitForSingleObject")
        return result == 258
    def wait(self):
        # Bounded handle waits allow keyboard interruption. No process enumeration.
        while True:
            result = K.WaitForSingleObject(self.h, 1000)
            if result == 0:
                break
            if result != 258:
                raise OSError(C.get_last_error(), "WaitForSingleObject")
        code = W.DWORD()
        if not K.GetExitCodeProcess(self.h, C.byref(code)):
            raise OSError(C.get_last_error(), "GetExitCodeProcess")
        return code.value

def new_task(a, mode, queue_scope=None, scoped=False, request_id=None):
    tid = uuid.uuid4().hex
    with Handle(os.getpid()) as worker, connection() as db:
        db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (tid,a.agent,mode,str(Path(a.cwd).resolve()),utc(),None,"starting",
                    int(a.notify),a.events,None,None,os.getpid(),worker.creation,None))
        if request_id is not None:
            if mode!="acpx-owned" or not exact_id(request_id):
                raise ValueError("Invalid cooperative request identity")
            db.execute("INSERT INTO cooperative_turns(task_id,request_id,phase) VALUES(?,?,'registered')",
                       (tid,request_id))
        if scoped:
            if mode not in ("native","acpx"):
                raise ValueError("Scoped ownership requires a one-shot launch")
            db.execute("INSERT INTO scoped_observers VALUES(?,?)",(tid,a.agent))
        if queue_scope is not None:
            record,session=queue_scope
            db.execute("INSERT INTO queued_requests VALUES(?,?,NULL,?)",(tid,record,session))
    return tid

def mark_running(tid,pid,creation):
    with connection() as db:
        db.execute("UPDATE tasks SET pid=?,creation=?,state='running' WHERE id=?",
                   (pid,creation,tid))

def event(tid,kind,code=None,final=True,key=None,disable_after=False,guard=None):
    key = key or kind
    # Transaction claims event before external side effect. No retries after ambiguous delivery.
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM tasks WHERE id=?",(tid,)).fetchone()
        if row is None:
            raise ValueError("Unknown task")
        if row["ended"] is not None or (guard is not None and not guard(db,row)):
            return False
        enabled = bool(row["enabled"]) and kind in row["filters"].split(",") and native.policy_enabled(db,row["agent"])
        delivery = "claimed" if enabled else "muted"
        inserted = db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?,?)",
                              (tid,key,utc(),delivery)).rowcount
        if not inserted:
            return False
        if final:
            db.execute("UPDATE tasks SET state=?,ended=?,exit_code=? WHERE id=?",
                       (kind,utc(),code,tid))
        if disable_after:
            db.execute("UPDATE tasks SET enabled=0 WHERE id=?",(tid,))
    if not enabled:
        return True
    label = {"process_succeeded":"Process exited successfully",
             "process_failed":"Process failed",
             "agent_failed":"Agent reported a terminal failure",
             "agent_outcome_unknown":"Agent outcome unverified",
             "execution_timeout":"ACPX response timed out",
             "cancelled":("Owned local execution cancelled" if row["mode"]=="owned" else
                          "Owned ACPX execution stopped (inspect provider outcome)" if row["mode"]=="acpx-owned"
                          else "ACPX reported cancellation"),
             "infrastructure_failure":"Monitoring or launch failed",
             "monitor_interrupted":"Monitor interrupted; task outcome unknown",
             "turn_completed":"Agent turn ending/completed (not verified task success)",
             "turn_stopped":"Agent turn ended without normal completion",
             "turn_failed":"Agent turn failed",
             "permission_required":"Agent reports a permission prompt",
             "user_input_required":"Agent reports user input requested",
             "authentication_required":"Agent reports authentication failure"}[kind]
    project = Path(row["project"]).name or "project"
    # Do not put raw prompt, arguments, terminal output or arbitrary event text in toast.
    body = f"{row['agent']} | {project[:80]} | {tid[:12]}"
    tag = hashlib.sha256((tid+":"+key).encode()).hexdigest()[:16]
    toast = ROOT / "bin/agent-toast.exe"
    result = "delivery-failed"
    try:
        p = subprocess.run(native.toast_command(toast,DB,tag,"AI agent: "+label,body),
                           capture_output=True,text=True,timeout=15,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        if p.returncode == 0:
            result = "history-confirmed" if "history-confirmed" in p.stdout else "submitted-not-in-history"
    except ValueError:
        result = "delivery-failed"
    except (OSError,subprocess.TimeoutExpired):
        result = "delivery-unknown"
    with connection() as db:
        db.execute("UPDATE events SET delivery=? WHERE task_id=? AND kind=?",
                   (result,tid,key))
    return True

def configured_windows_paths():
    # Read the configured machine/user PATH, never modify either. A long-lived
    # scheduler or remote shell may have inherited an older environment.
    import winreg
    for hive,key in ((winreg.HKEY_LOCAL_MACHINE,
                      r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                     (winreg.HKEY_CURRENT_USER,"Environment")):
        try:
            with winreg.OpenKey(hive,key,0,winreg.KEY_QUERY_VALUE) as handle:
                value,kind=winreg.QueryValueEx(handle,"Path")
        except OSError:
            continue
        if isinstance(value,str) and kind in (winreg.REG_SZ,winreg.REG_EXPAND_SZ):
            yield os.path.expandvars(value) if kind==winreg.REG_EXPAND_SZ else value


def resolve_executable(name):
    # Exact supported filenames only: no shell expansion, PATHEXT guessing,
    # implicit current-directory search, relative entries or UNC probing.
    if name not in ("acpx.cmd","codex.cmd","opencode.cmd","node.exe",
                    "claude.exe","copilot.exe","agy.exe"):
        raise ValueError("Unsupported executable name")
    seen=set()
    def search(value,source):
        for item in value.split(os.pathsep):
            directory=Path(item.strip().strip('"'))
            if not directory.is_absolute() or not re.fullmatch(r"[A-Za-z]:",directory.drive):
                continue
            key=os.path.normcase(os.path.normpath(str(directory)))
            if key in seen:
                continue
            seen.add(key)
            candidate=directory/name
            try:
                if candidate.is_file():
                    return str(candidate.resolve(strict=True)),source
            except OSError:
                continue
        return None
    found=search(os.environ.get("PATH",""),"process_path")
    if found:
        return found
    for value in configured_windows_paths():
        found=search(value,"configured_path")
        if found:
            return found
    raise FileNotFoundError(name)


def exe(name):
    return resolve_executable(name)[0]


def executable_status(name):
    try:
        _,source=resolve_executable(name)
        return source
    except FileNotFoundError:
        return "missing"

class InvocationError(ValueError):
    def __init__(self,code):
        super().__init__(code)
        self.code=code


# Documented ACPX 0.23 global options with values; do not mistake an
# option value or prompt for a subcommand when normalizing --format.
ACPX_GLOBAL_VALUES={"--agent","--cwd","--auth-policy","--non-interactive-permissions",
                    "--permission-policy","--policy","--format","--model","--allowed-tools",
                    "--max-turns","--system-prompt","--append-system-prompt",
                    "--prompt-retries","--timeout","--ttl","--mcp-config"}


def validated_acpx_args(a):
    args=list(a.args)
    if args[:1]==["--"]: args=args[1:]
    if "--no-wait" in args:
        raise InvocationError("no_wait_unsupported")
    if not a.structured:
        return args
    normalized=[]
    i=0
    while i<len(args):
        arg=args[i]
        if arg==a.agent:
            if args[i+1:i+2] not in (["exec"],["prompt"]):
                raise InvocationError("structured_requires_matching_exec_or_prompt")
            # Global output options must precede the explicit subcommand.
            if any(x=="--format" or x.startswith("--format=") for x in args[i+2:]):
                raise InvocationError("structured_format_after_subcommand")
            return ["--format","json",*normalized,*args[i:]]
        name,sep,value=arg.partition("=")
        if name in ACPX_GLOBAL_VALUES:
            if not sep:
                if i+1>=len(args) or args[i+1].startswith("--"):
                    raise InvocationError("missing_global_option_value")
                value=args[i+1]
            width=1 if sep else 2
            if name=="--format":
                if value!="json":
                    raise InvocationError("structured_format_conflict")
                # An explicit compatible JSON format is redundant, not an error.
            else:
                normalized.extend(args[i:i+width])
            i+=width
        elif arg.startswith("-"):
            normalized.append(arg)
            i+=1
        else:
            break
    raise InvocationError("structured_requires_matching_exec_or_prompt")


def command(a,tid):
    args = a.args
    if args and args[0] == "--":
        args = args[1:]
    if a.mode == "acpx":
        args=validated_acpx_args(a)
        entry = Path(exe("acpx.cmd")).parent/"node_modules/acpx/dist/cli.js"
        if not entry.is_file():
            raise FileNotFoundError("Installed ACPX entry point")
        return [exe("node.exe"),str(entry),*args]
    if a.agent == "codex":
        entry = Path(exe("codex.cmd")).parent/"node_modules/@openai/codex/bin/codex.js"
        if not entry.is_file():
            raise FileNotFoundError("Installed Codex entry point")
        if a.structured:
            if "exec" not in args:
                raise ValueError("Structured Codex requires exec")
            if "--json" not in args:
                pos=args.index("exec")+1
                args=[*args[:pos],"--json",*args[pos:]]
        return [exe("node.exe"),str(entry),*args]
    if a.agent == "opencode":
        entry = Path(exe("opencode.cmd")).parent/"node_modules/opencode-ai/bin/opencode.exe"
        if not entry.is_file():
            raise FileNotFoundError("Installed OpenCode entry point")
        return [str(entry),*args]
    names = {"claude":"claude.exe","copilot":"copilot.exe","antigravity":"agy.exe"}
    if a.agent == "fixture":
        return [sys.executable,*args]
    if a.turn_hooks:
        if any(x=="--settings" or x.startswith("--settings=") for x in args):
            raise ValueError("Existing --settings must not be overwritten")
        handler={"type":"command","command":sys.executable,
                 "args":[str(Path(__file__).resolve()),"hook"],
                 "timeout":15,"onFailure":"continue"}
        hooks={name:[{"hooks":[handler]}] for name in
               ("UserPromptSubmit","Stop","StopFailure","Notification")}
        args=["--settings",json.dumps({"hooks":hooks},ensure_ascii=True),*args]
        with connection() as db:
            db.execute("INSERT INTO hook_state VALUES(?,?,?)",(tid,0,int(a.next_turn)))
    return [exe(names[a.agent]),*args]

def classify(mode, code):
    if code == 0:
        return "process_succeeded"
    if mode == "acpx" and code == 3:
        return "execution_timeout"
    # Other nonzero results are deliberately not guessed to be cancellation/auth.
    return "process_failed"

def run_diagnostic(tid,stage,exc):
    # No raw exception messages, filenames, arguments or output are retained.
    data={"stage":stage,"error_type":type(exc).__name__,
          "errno":getattr(exc,"errno",None),"winerror":getattr(exc,"winerror",None)}
    try:
        with connection() as db:
            db.execute("INSERT OR REPLACE INTO run_diagnostics VALUES(?,?,?,?,?)",
                       (tid,data["stage"],data["error_type"],data["errno"],data["winerror"]))
    except (OSError,sqlite3.Error):
        data["diagnostic_persistence_failed"]=True
    return data


def forward_structured_line(line):
    stream=sys.stdout
    if hasattr(stream,"buffer"):
        stream.buffer.write(line.encode("utf-8"))
        stream.buffer.flush()
    else:
        stream.write(line)
        stream.flush()


def provider_error_envelope(text):
    """Recognize the legacy Codex ACP untagged service-error envelope, not prose."""
    if not isinstance(text,str) or len(text)>16384:
        return False
    try:
        value=json.loads(text)
    except (ValueError,TypeError):
        return False
    if not isinstance(value,dict) or value.get("type")!="error":
        return False
    status=value.get("status")
    error=value.get("error")
    return (type(status) is int and 400<=status<=599 and isinstance(error,dict)
            and isinstance(error.get("type"),str) and bool(error["type"])
            and isinstance(error.get("message"),str) and bool(error["message"].strip())
            and isinstance(error.get("code"),str) and bool(error["code"]))


def typed_session_failure(result):
    # Codex ACP AIR extension: a terminal response may say end_turn AND
    # carry an error. Warnings are not terminal failures.
    obj=result
    for key in ("_meta","jetbrains","air","sessionFailure"):
        obj=obj.get(key) if isinstance(obj,dict) else None
    return isinstance(obj,dict) and obj.get("severity")=="error"


def valid_rpc_error(value):
    return (isinstance(value,dict) and type(value.get("code")) is int
            and isinstance(value.get("message"),str))


def structured_result(p,a,tid):
    prompts={}
    other_requests={}
    codex_adapter=False
    terminal=None
    forwarding_failed=False
    priority={None:0,"cancelled":1,"agent_outcome_unknown":2,"agent_failed":3}

    def adverse(outcome):
        nonlocal terminal
        if priority[outcome]>priority[terminal]:
            terminal=outcome

    for line in p.stdout:
        if a.forward_output and not forwarding_failed:
            try:
                forward_structured_line(line)
            except (OSError,ValueError) as exc:
                # Keep draining the child stream after a consumer failure.
                forwarding_failed=True
                data=run_diagnostic(tid,"forward_output",exc)
                try:
                    emit({"task_id":tid,"event":"output_forwarding_failed",**data},sys.stderr)
                except (OSError,ValueError):
                    pass  # The consumer may have disconnected both streams.
        try:
            x=json.loads(line)
        except (ValueError,TypeError):
            continue
        if not isinstance(x,dict):
            continue
        kind=None
        if a.mode=="acpx" and x.get("jsonrpc")=="2.0":
            ident=x.get("id")
            method=x.get("method")
            result=x.get("result")
            params=x.get("params")
            valid_id=type(ident) in (int,str)
            if method=="session/prompt" and valid_id:
                session=params.get("sessionId") if isinstance(params,dict) else None
                if ident in prompts:
                    adverse("agent_outcome_unknown")
                prompts[ident]={"session":session,"legacy_error":False,"tagged":False,
                                "ambiguous":ident in other_requests or ident in prompts}
            elif isinstance(method,str) and valid_id:
                # ACPX's flattened trace does not identify request direction.
                # Same IDs in overlapping requests cannot be reliably attributed.
                other_requests[ident]=method if ident not in other_requests else None
                if ident in prompts:
                    prompts[ident]["ambiguous"]=True
            elif method=="session/update" and codex_adapter and isinstance(params,dict):
                session=params.get("sessionId")
                candidates=[v for v in prompts.values() if isinstance(session,str)
                            and v["session"]==session]
                update=params.get("update")
                if len(candidates)==1 and isinstance(update,dict) and update.get("sessionUpdate")=="agent_message_chunk":
                    content=update.get("content")
                    text=content.get("text") if isinstance(content,dict) and content.get("type")=="text" else None
                    if isinstance(text,str) and text.strip():
                        current=candidates[0]
                        meta=update.get("_meta")
                        phase_meta=meta.get("codex") if isinstance(meta,dict) else None
                        phase=phase_meta.get("phase") if isinstance(phase_meta,dict) else None
                        message_id=update.get("messageId")
                        tagged=isinstance(message_id,str) and bool(message_id)
                        if phase=="final_answer" or (phase is None and tagged):
                            current["tagged"]=True
                        elif not tagged and phase is None and provider_error_envelope(text):
                            current["legacy_error"]=True
            elif valid_id and "method" not in x:
                observed=prompts.get(ident)
                if observed is not None and observed["ambiguous"]:
                    prompts.pop(ident)
                    other_requests.pop(ident,None)
                    adverse("agent_outcome_unknown")
                    kind="turn_stopped"
                elif observed is not None:
                    # Reject malformed or unknown terminal frames without
                    # consuming the request; EOF then reports uncertainty.
                    reason=result.get("stopReason") if isinstance(result,dict) else None
                    rpc_failure=("result" not in x and valid_rpc_error(x.get("error")))
                    valid_result=("error" not in x and reason in (
                        "end_turn","cancelled","max_tokens","max_turn_requests","refusal"))
                    if rpc_failure or valid_result:
                        prompts.pop(ident)
                        if rpc_failure or typed_session_failure(result):
                            adverse("agent_failed")
                            kind="turn_failed"
                        elif reason=="end_turn":
                            usage=result.get("usage")
                            output_evidence=(observed["tagged"] or
                                isinstance(usage,dict) and type(usage.get("outputTokens")) is int
                                and usage["outputTokens"]>0)
                            if observed["legacy_error"]:
                                # A contradictory answer/usage is not proof of
                                # recovery: the v1 trace cannot resolve it.
                                if output_evidence:
                                    adverse("agent_outcome_unknown")
                                    kind="turn_stopped"
                                else:
                                    adverse("agent_failed")
                                    kind="turn_failed"
                            elif a.agent=="codex" and not output_evidence:
                                # No proof of model output: the legacy adapter
                                # may have hidden a provider failure in prose.
                                adverse("agent_outcome_unknown")
                                kind="turn_stopped"
                            else:
                                kind="turn_completed"
                        elif reason=="cancelled":
                            adverse("cancelled")
                            kind="turn_stopped"
                        else:
                            kind="turn_stopped"
                elif ident in other_requests:
                    request=other_requests.pop(ident)
                    if request=="initialize" and a.agent=="codex" and "error" not in x and isinstance(result,dict):
                        info=result.get("agentInfo")
                        codex_adapter=(isinstance(info,dict) and
                                       info.get("name")=="@agentclientprotocol/codex-acp")
        elif a.mode=="native" and a.agent=="codex":
            kind={"turn.completed":"turn_completed",
                  "turn.failed":"turn_failed"}.get(x.get("type")) if isinstance(x.get("type"),str) else None
            if kind=="turn_failed":
                adverse("agent_failed")
        if kind:
            event(tid,kind,final=False)
    if prompts:
        adverse("agent_outcome_unknown")
        event(tid,"turn_stopped",final=False)
    return p.wait(),terminal,forwarding_failed


def hook(a):
    # Fail open: notification hooks cannot change agent decisions or permissions.
    try:
        tid=os.environ.get("AGENT_NOTIFY_TASK_ID","")
        if len(tid)!=32 or any(c not in "0123456789abcdef" for c in tid):
            return 0
        raw=sys.stdin.buffer.read(1024*1024+1)
        if len(raw)>1024*1024:
            return 0
        x=json.loads(raw)
        if not isinstance(x,dict) or x.get("agent_id"):
            return 0
        name=x.get("hook_event_name")
        with connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT h.*,t.agent,t.ended FROM hook_state h JOIN tasks t ON t.id=h.task_id WHERE h.task_id=?",(tid,)).fetchone()
            if row is None or row["agent"]!="claude" or row["ended"] is not None:
                return 0
            if name=="UserPromptSubmit":
                db.execute("UPDATE hook_state SET turn_no=turn_no+1 WHERE task_id=?",(tid,))
                return 0
            turn=row["turn_no"]
            next_only=bool(row["next_only"])
        kind=None
        terminal=False
        if name=="Stop":
            if x.get("stop_hook_active"):
                return 0
            kind="turn_completed"; terminal=True
        elif name=="StopFailure":
            kind="authentication_required" if x.get("error")=="authentication_failed" else "turn_failed"
            terminal=True
        elif name=="Notification":
            kind={"permission_prompt":"permission_required","idle_prompt":"user_input_required",
                  "elicitation_dialog":"user_input_required"}.get(x.get("notification_type"))
        if kind:
            event(tid,kind,final=False,key=f"{kind}:{turn}",disable_after=next_only and terminal)
    except (OSError,ValueError,TypeError,sqlite3.Error):
        # Do not leak payloads, and do not block the agent.
        pass
    return 0

def routine_diagnostic(a):
    args=list(a.args)
    if args and args[0]=="--": args=args[1:]
    if args in (["--version"],["-V"],["--help"],["-h"],["version"],["help"]):
        return True
    if a.mode=="acpx" and a.agent in args:
        tail=args[args.index(a.agent)+1:]
        if tail and tail[0] in ("status","sessions","config","help","cancel","set","set-mode"):
            return True
        if tail in (["--help"],["-h"]): return True
    if a.mode=="native":
        if len(args)>=1 and args[0] in ("auth","login","logout","mcp","models","plugin","plugins","debug","doctor","update","install","config","completion","help","agent","agents"):
            return True
    return False

def one_shot_owner(a):
    if a.mode=="native":
        return True  # Explicitly owned direct process, including interactive runs.
    if a.mode!="acpx":
        return False
    # Only recognize a conservative subset of documented global options.
    # Never mistake an option value for the explicit agent subcommand.
    valued={"--cwd","--auth-policy","--timeout","--format","--ttl",
            "--permission-policy","--mcp-config","--max-turns","--system-prompt"}
    switches={"--deny-all","--no-fs","--no-terminal","--json-strict",
              "--suppress-reads","--verbose"}
    args=list(a.args)
    if args[:1]==["--"]: args=args[1:]
    i=0
    while i<len(args):
        arg=args[i]
        if arg==a.agent:
            return args[i+1:i+2]==["exec"]
        if arg in switches:
            i+=1
        elif arg in valued:
            if i+1>=len(args) or args[i+1].startswith("--"): return False
            i+=2
        elif "=" in arg and arg.split("=",1)[0] in valued:
            i+=1
        else:
            return False
    return False

def observer_environment(owner=None, notify=True):
    env=os.environ.copy()
    env.pop("AGENT_NOTIFY_TASK_ID",None)
    env.pop("AGENT_NOTIFY_OWNER_TASK",None)
    env["AGENT_NOTIFY_WRAPPED"]="1"
    if owner:
        env["AGENT_NOTIFY_OWNER_TASK"]=owner
    elif not notify:
        # Preserve legacy persistent ACPX policy until exact attribution exists.
        env["AGENT_NOTIFY_MUTE"]="1"
    return env

class RootMemoryCounters(C.Structure):
    """PROCESS_MEMORY_COUNTERS_EX; all sizes are native SIZE_T bytes."""
    _fields_ = [("cb", W.DWORD), ("PageFaultCount", W.DWORD)] + [
        (name, C.c_size_t) for name in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
            "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
            "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]


def root_resource_metrics(p):
    """Best-effort counters for the exact completed Popen process, never its tree."""
    unknown = {"status": "unknown", "scope": "root-process-only"}
    try:
        if p.returncode is None:
            return {**unknown, "reason": "process_not_finished"}
        # On supported CPython/Windows Popen owns this handle until disposal.
        # Do not reopen a PID after exit: that could identify a different process.
        handle = int(p._handle)
        query = C.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
        query.argtypes = [W.HANDLE, C.POINTER(RootMemoryCounters), W.DWORD]
        query.restype = W.BOOL
        counters = RootMemoryCounters()
        counters.cb = C.sizeof(counters)
        if not query(handle, C.byref(counters), counters.cb):
            return {**unknown, "reason": "native_query_failed"}
        if not counters.PeakWorkingSetSize or not counters.PeakPagefileUsage:
            return {**unknown, "reason": "missing_peak_counters"}
        return {"status": "observed", "scope": "root-process-only",
                "method": "win-native-peak",
                "peak_working_set_bytes": counters.PeakWorkingSetSize,
                "peak_process_commit_bytes": counters.PeakPagefileUsage}
    except (Exception, KeyboardInterrupt):
        # Optional diagnostic failure must not change the child outcome or
        # trigger a replay. No exception messages or private arguments emitted.
        return {**unknown, "reason": "counter_unavailable"}


def resource_receipt(a, p=None):
    if not getattr(a, "resource_metrics", False):
        return {}
    if p is None:
        return {"resource_metrics": {"status": "unknown", "scope": "root-process-only",
                                     "reason": "monitor_or_launch_incomplete"}}
    return {"resource_metrics": root_resource_metrics(p)}


def run(a):
    a.notify=(a.agent!="fixture") if a.notify is None else a.notify
    if routine_diagnostic(a) or os.environ.get("AGENT_NOTIFY_MUTE")=="1":
        a.notify=False
    if a.mode=="native" and a.agent not in ("codex","claude","copilot","opencode","antigravity","fixture"):
        raise ValueError("Unknown direct CLI adapter")
    if a.mode=="acpx" and a.agent not in a.args:
        raise ValueError("ACPX invocation must contain the matching agent identifier")
    if a.structured and (not a.headless or (a.mode=="native" and a.agent!="codex")):
        raise ValueError("Structured mode requires a headless ACPX or Codex exec")
    if a.turn_hooks and (a.mode!="native" or a.agent!="claude" or a.structured):
        raise ValueError("Turn hooks supported only for direct Claude Code")
    if a.next_turn and not a.turn_hooks:
        raise ValueError("Next-turn mode requires --turn-hooks; one-shot tasks already scope to one command")
    if a.turn_hooks and a.events==DEFAULT_EVENTS:
        a.events="turn_completed,turn_failed,permission_required,user_input_required,authentication_required,process_failed,infrastructure_failure,monitor_interrupted"
    if a.mode=="acpx":
        validated_acpx_args(a)
    metrics_enabled=getattr(a,"resource_metrics",False)
    if metrics_enabled and not a.headless:
        raise ValueError("Resource metrics require a headless run")
    # Prepare the optional incomplete receipt before launching or registering.
    # Recovery handlers never call any optional measurement code.
    incomplete_metrics={"resource_metrics":{"status":"unknown","scope":"root-process-only",
                        "reason":"monitor_or_launch_incomplete"}} if metrics_enabled else {}
    scoped=one_shot_owner(a)
    tid = new_task(a,a.mode,scoped=scoped)
    emit({"task_id":tid,"event":"registered"},sys.stderr)
    p=None
    identity_recorded=False
    stage="resolve_command"
    try:
        cmd = command(a,tid)
        env=observer_environment(tid if scoped else None,a.notify)
        if a.turn_hooks:
            env["AGENT_NOTIFY_TASK_ID"]=tid
        stage="spawn"
        p = subprocess.Popen(cmd,cwd=a.cwd,shell=False,
                             stdin=subprocess.DEVNULL if a.headless else None,
                             stdout=subprocess.PIPE if a.structured else None,
                             text=a.structured,encoding="utf-8" if a.structured else None,
                             errors="replace" if a.structured else None,env=env)
        # Supported CPython/Windows Popen owns the exact process handle until
        # disposal. Borrow it without closing or reopening a numeric PID.
        stage="record_identity"
        try:
            creation=process_creation(int(p._handle))
            mark_running(tid,p.pid,creation)
            identity_recorded=True
        except OSError:
            # Preserve the exit receipt if even the retained identity query fails
            # after a rapid exit; a live child remains an interrupted observation.
            if p.poll() is None:
                raise
        stage="monitor"
        if a.structured:
            code,terminal,failed_forwarding=structured_result(p,a,tid)
        else:
            code,terminal,failed_forwarding=p.wait(),None,False
        # Preserve existing nonzero process-failure/timeout subscriptions and
        # cancellation semantics. Inference failure can override a zero exit.
        process_precedence=(a.mode=="acpx" and code==3 or
                            code and terminal in ("agent_failed","agent_outcome_unknown"))
        state=classify(a.mode,code) if process_precedence else (terminal or classify(a.mode,code))
        stage="finalize"
        event(tid,state,code)
        effective_code=code or (130 if state=="cancelled" else
            int(failed_forwarding or terminal in ("agent_failed","agent_outcome_unknown")))
        metrics={}
        if metrics_enabled:
            # The terminal outcome is already established. The entire optional
            # observation boundary, including receipt construction, is best effort.
            try:
                metrics=resource_receipt(a,p)
            except (Exception, KeyboardInterrupt):
                metrics={"resource_metrics":{"status":"unknown","scope":"root-process-only",
                                             "reason":"counter_unavailable"}}
        emit({"task_id":tid,"exit_code":code,"effective_exit_code":effective_code,"state":state,
              "agent_outcome":terminal,"output_forwarding_failed":failed_forwarding,**metrics},sys.stderr)
        return effective_code
    except KeyboardInterrupt:
        live=p is not None and p.poll() is None
        run_diagnostic(tid,stage,KeyboardInterrupt())
        event(tid,"monitor_interrupted",final=not live,
              key="monitor_interrupted:run" if live else None)
        emit({"task_id":tid,"state":"monitor_interrupted","child_pid":p.pid if p is not None else None,
              "child_running":live,"recoverable_identity":live and identity_recorded,
              "retry_automatically":False,**incomplete_metrics},sys.stderr)
        return 130
    except (OSError,ValueError,sqlite3.Error) as exc:
        # Never settle a still-running child as a completed launch failure.
        live=p is not None and p.poll() is None
        recoverable=live and identity_recorded
        state="monitor_interrupted" if live else "infrastructure_failure"
        try:
            data=run_diagnostic(tid,stage,exc)
            event(tid,state,final=not live,key="monitor_interrupted:run" if live else None)
        except (OSError,ValueError,sqlite3.Error):
            data={"stage":stage,"error_type":type(exc).__name__,"diagnostic_persistence_failed":True}
        emit({"task_id":tid,"state":state,"child_pid":p.pid if p is not None else None,
              "child_running":live,"recoverable_identity":recoverable,
              "retry_automatically":False,**data,**incomplete_metrics},sys.stderr)
        return 1
    finally:
        if p is not None and p.stdout is not None:
            p.stdout.close()


# ACPX 0.23.0 and 0.24.0 emit record-bound acknowledgements and passive journals.
# Pin observed protocols, rather than guessing across future versions.
QUEUE_EVENTS = "turn_completed,turn_failed,turn_stopped,cancelled,monitor_interrupted"
QUEUE_PROTOCOLS = ("0.23.0", "0.24.0")
def queue_identity(value):
    return isinstance(value,str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}",value) is not None

def acpx_queue_command(agent,cwd):
    entry=Path(exe("acpx.cmd")).parent/"node_modules/acpx/dist/cli.js"
    package=json.loads((entry.parent.parent/"package.json").read_text(encoding="utf-8"))
    if package.get("version") not in QUEUE_PROTOCOLS or not entry.is_file():
        raise ValueError("Unsupported ACPX queue/watch protocol version")
    return [exe("node.exe"),str(entry),"--cwd",str(Path(cwd).resolve()),
            "--format","json","--json-strict","--suppress-reads"]

def queue_environment(notify):
    env=observer_environment(notify=notify)
    env["PYTHONDONTWRITEBYTECODE"]="1"
    return env

def queue_ack(output,record):
    values=[]
    for line in output.splitlines():
        try: value=json.loads(line)
        except ValueError: continue
        if isinstance(value,dict) and value.get("action")=="prompt_queued":
            values.append(value)
    if len(values)!=1:
        raise ValueError("Expected one ACPX queue acknowledgement")
    value=values[0]
    if value.get("acpxRecordId")!=record or not queue_identity(value.get("requestId")):
        raise ValueError("Queue acknowledgement identity mismatch")
    return value["requestId"]

def queue_observation(value,record,request):
    """Validate record scope and correlate exactly one request; no raw content stored."""
    if not isinstance(value,dict) or value.get("type") not in ("message","turn_started","turn_result"):
        raise ValueError("Unexpected journal event")
    cursor=value.get("cursor")
    if not isinstance(cursor,str) or len(cursor)>1024 or not re.fullmatch(r"[A-Za-z0-9_-]+",cursor):
        raise ValueError("Invalid journal cursor")
    try:
        decoded=json.loads(base64.urlsafe_b64decode(cursor+"="*((-len(cursor))%4)))
    except (ValueError,TypeError,UnicodeError) as exc:
        raise ValueError("Invalid journal cursor") from exc
    if (not isinstance(decoded,list) or len(decoded)!=2 or decoded[0]!=record
            or type(decoded[1]) is not int or decoded[1]<0):
        raise ValueError("Foreign or malformed journal cursor")
    if value.get("requestId")!=request:
        return None
    kind=value["type"]
    if kind=="turn_started": return "running"
    if kind!="turn_result": return None
    result=value.get("result")
    if not isinstance(result,dict): raise ValueError("Malformed turn result")
    status=result.get("status")
    if status=="cancelled": return "cancelled"
    if status=="failed":
        error=result.get("error")
        if isinstance(error,dict) and error.get("detailCode")=="WATCH_OUTCOME_UNKNOWN":
            return "outcome_unknown"
        return "turn_failed"
    if status=="completed":
        reason=result.get("stopReason")
        if reason=="end_turn": return "turn_completed"
        if reason=="cancelled": return "cancelled"
        if reason in ("max_tokens","max_turn_requests","refusal"): return "turn_stopped"
        return "outcome_unknown"
    raise ValueError("Unknown turn result status")

def queue_unknown(tid):
    # Keep the row recoverable; a monitoring failure is not agent failure.
    with connection() as db:
        db.execute("UPDATE tasks SET state='outcome_unknown' WHERE id=? AND ended IS NULL",(tid,))
    event(tid,"monitor_interrupted",final=False)

def queue_register(a):
    if not queue_identity(a.record) or not queue_identity(a.session):
        raise ValueError("Explicit simple record and named session required")
    path=Path(a.file).resolve(strict=True)
    if not path.is_file(): raise ValueError("Prompt file must be a regular file")
    if not 1<=a.watch_timeout<=86400 or not 1<=a.submit_timeout<=86400:
        raise ValueError("Observation or submission timeout out of range")
    if a.timeout is not None and not 1<=a.timeout<=86400:
        raise ValueError("Explicit execution timeout out of range")
    a.notify=(a.agent!="fixture") if a.notify is None else a.notify
    if os.environ.get("AGENT_NOTIFY_MUTE")=="1": a.notify=False
    if a.events==DEFAULT_EVENTS: a.events=QUEUE_EVENTS
    cmd=acpx_queue_command(a.agent,a.cwd)
    # Explicit safe defaults; only a task-authorized policy file can override deny.
    permission=["--deny-all"]
    if a.permission_policy:
        policy=Path(a.permission_policy).resolve(strict=True)
        if not policy.is_file(): raise ValueError("Permission policy must be a file")
        permission=["--permission-policy",str(policy)]
    try:
        scoped=subprocess.run([*cmd[:4],"--format","quiet",a.agent,"sessions","show",a.session],
                              stdin=subprocess.DEVNULL,capture_output=True,text=True,
                              encoding="utf-8",errors="replace",timeout=15,env=queue_environment(a.notify))
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Session identity lookup timed out; no submission attempted") from exc
    if scoped.returncode or scoped.stdout.strip()!=a.record:
        raise ValueError("Named session does not match the exact cwd and record")
    cmd += ["--auth-policy",a.auth_policy,*permission,"--no-fs","--no-terminal"]
    # Omission preserves ACPX configuration; no wrapper-imposed agent deadline.
    if a.timeout is not None:
        cmd += ["--timeout",str(a.timeout)]
    cmd += [a.agent,"prompt","--session",a.session,
            "--expect-record",a.record,"--no-wait","--file",str(path)]
    tid=new_task(a,"acpx-queue",(a.record,a.session))
    emit({"task_id":tid,"event":"submitting"},sys.stderr)
    try:
        result=subprocess.run(cmd,stdin=subprocess.DEVNULL,capture_output=True,text=True,
                              encoding="utf-8",errors="replace",timeout=a.submit_timeout,env=queue_environment(a.notify))
        if result.returncode!=0:
            raise ValueError("Submission not acknowledged")
        request=queue_ack(result.stdout,a.record)
    except (OSError,ValueError,subprocess.TimeoutExpired):
        # No safe automatic retry, even when acknowledgement was lost.
        emit({"task_id":tid,"state":"submission_outcome_unknown","retry_automatically":False})
        event(tid,"monitor_interrupted")
        return 1
    receipt={"task_id":tid,"record_id":a.record,"request_id":request}
    # Expose the exact acknowledgement before any subsequent persistence can fail.
    emit({**receipt,"event":"acknowledged"},sys.stderr)
    try:
        queue_save_ack(tid,a.record,request)
    except (OSError,ValueError,sqlite3.Error):
        # The intent already exists. A verified acknowledgement can be restored
        # through queue-watch without issuing a new prompt.
        emit({**receipt,"state":"acknowledged_persistence_failed","retry_automatically":False})
        try: queue_unknown(tid)
        except (OSError,ValueError,sqlite3.Error): pass
        return 1
    try:
        worker=subprocess.Popen([sys.executable,"-B",str(Path(__file__).resolve()),
                                 "queue-watch",tid,"--watch-timeout",str(a.watch_timeout)],
                                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                env=queue_environment(a.notify),
                                creationflags=subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP)
    except OSError:
        queue_unknown(tid)
        emit({"task_id":tid,"record_id":a.record,"request_id":request,"state":"queued_monitor_not_started"})
        return 1
    emit({"task_id":tid,"record_id":a.record,"request_id":request,
          "state":"queued","watcher_pid":worker.pid})
    return 0

def queue_worker_state(pid,creation):
    """Do not treat access denial or unverifiable identity as a dead owner."""
    if pid == 0 and creation == "":
        return "unowned"
    if type(pid) is not int or pid <= 0 or not creation:
        return "unknown"
    try:
        # A terminated process can retain a signaled handle and creation token
        # while its executable-image query is no longer available.
        with Handle(pid,query_image=False) as worker:
            return "live" if worker.creation == creation and worker.running() else "gone"
    except OSError as exc:
        # OpenProcess returns ERROR_INVALID_PARAMETER for a nonexistent PID.
        # Other failures (including access denied) are not proof of death.
        absent=(exc.errno==87 or getattr(exc,"winerror",None)==87) and "OpenProcess" in str(exc)
        return "gone" if absent else "unknown"

def queue_save_ack(tid,record,request,recovery=False):
    if not queue_identity(record) or not queue_identity(request):
        raise ValueError("Invalid acknowledgement identity")
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT t.*,q.record_id,q.request_id FROM tasks t JOIN queued_requests q ON q.task_id=t.id WHERE t.id=?",(tid,)).fetchone()
        if row is None or row["mode"]!="acpx-queue" or row["ended"] is not None or row["record_id"]!=record:
            raise ValueError("Acknowledgement does not match a pending submission")
        if row["request_id"] not in (None,request):
            raise ValueError("Acknowledgement cannot replace a recorded request")
        if recovery and queue_worker_state(row["worker_pid"],row["worker_creation"]) not in ("gone","unowned"):
            raise ValueError("Submitter or watcher is still active")
        db.execute("UPDATE queued_requests SET request_id=? WHERE task_id=?",(request,tid))
        db.execute("UPDATE tasks SET state='queued',worker_pid=0,worker_creation='' WHERE id=?",(tid,))

def queue_claim(tid):
    with Handle(os.getpid()) as worker, connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT t.*,q.record_id,q.request_id,q.session_name FROM tasks t JOIN queued_requests q ON q.task_id=t.id WHERE t.id=?",(tid,)).fetchone()
        if row is None: raise ValueError("Unknown acknowledged queue task")
        if row["ended"] is not None: return None
        if row["request_id"] is None: raise ValueError("No verified acknowledgement; do not resubmit")
        if row["worker_pid"]!=os.getpid() and queue_worker_state(row["worker_pid"],row["worker_creation"]) not in ("gone","unowned"):
            return None
        db.execute("UPDATE tasks SET worker_pid=?,worker_creation=?,state='watching' WHERE id=?",
                   (os.getpid(),worker.creation,tid))
        return dict(row)

def queue_watch(a):
    if not 1<=a.watch_timeout<=86400: raise ValueError("Watch timeout out of range")
    record=getattr(a,"record",None)
    request=getattr(a,"request_id",None)
    if record is not None or request is not None:
        if not record or not request:
            raise ValueError("Recovery requires both exact acknowledgement IDs")
        queue_save_ack(a.id,record,request,recovery=True)
    row=queue_claim(a.id)
    if row is None: return 0
    stop=threading.Event()
    try:
        cmd=acpx_queue_command(row["agent"],row["project"])
        cmd += [row["agent"],"sessions","watch","--name",row["session_name"]]
        with contained_process(cmd,env=queue_environment(bool(row["enabled"])),capture_stdout=True) as (_,stream):
            try:
                # Bounded reader: don't accumulate arbitrarily long or unbounded raw output.
                inbox=thread_queue.Queue(maxsize=16)
                def put(item):
                    while not stop.is_set():
                        try: inbox.put(item,timeout=.1); return
                        except thread_queue.Full: pass
                def read():
                    try:
                        while not stop.is_set():
                            line=stream.readline(4*1024*1024+1)
                            if not line or len(line)>4*1024*1024: break
                            put(line)
                    except OSError: pass
                    finally: put(None)
                reader=threading.Thread(target=read,daemon=True)
                reader.start()
                deadline=time.monotonic()+a.watch_timeout
                while time.monotonic()<deadline:
                    try: line=inbox.get(timeout=min(.5,max(.01,deadline-time.monotonic())))
                    except thread_queue.Empty: continue
                    if line is None: break
                    kind=queue_observation(json.loads(line),row["record_id"],row["request_id"])
                    if kind=="running":
                        with connection() as db:
                            db.execute("UPDATE tasks SET state='running' WHERE id=? AND ended IS NULL",(a.id,))
                    elif kind=="outcome_unknown": break
                    elif kind:
                        event(a.id,kind)
                        return 0
                queue_unknown(a.id)
                return 2
            finally:
                stop.set()
    except (OSError,ValueError,TypeError,sqlite3.Error,KeyboardInterrupt):
        queue_unknown(a.id)
        return 2


@contextmanager
def read_connection():
    """Read existing state without creating a database or upgrading its schema."""
    db=sqlite3.connect(DB.as_uri()+"?mode=ro",uri=True,timeout=5)
    db.row_factory=sqlite3.Row
    try:
        yield db
    finally:
        db.close()

def recovery_delay(attempts):
    # 15 minutes, doubling to a maximum of 2 hours. This is a passive
    # observer retry delay, not a prompt or notification retry.
    return min(7200,900*2**min(3,max(0,attempts-1)))


def recovery_eligible_at(stamp,attempts):
    if not stamp or not attempts:
        return None
    previous=dt.datetime.fromisoformat(stamp)
    if previous.tzinfo is None:
        raise ValueError("Recovery timestamp lacks timezone")
    # Preserve the recorded deadline. The planner exposes large backwards
    # clock jumps; manual queue-recover can bypass the delay explicitly.
    return previous+dt.timedelta(seconds=recovery_delay(attempts))


def queue_recovery_inventory(db,limit,backoff=False):
    now=dt.datetime.now(dt.timezone.utc)
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"tasks","queued_requests"}<=tables:
        return []
    has_attempts="queue_recovery_attempts" in tables
    columns=("a.ordinal,a.attempts,a.selected_at,a.outcome" if has_attempts else
             "NULL AS ordinal,0 AS attempts,NULL AS selected_at,NULL AS outcome")
    join=" LEFT JOIN queue_recovery_attempts a ON a.task_id=t.id" if has_attempts else ""
    rows=db.execute("""SELECT t.id,t.state,t.worker_pid,t.worker_creation,q.request_id,"""+
        columns+""" FROM tasks t LEFT JOIN queued_requests q ON q.task_id=t.id"""+join+
        """ WHERE t.mode='acpx-queue' AND t.ended IS NULL
        ORDER BY COALESCE(ordinal,0),t.started,t.id""").fetchall()
    result=[]
    selected=0
    for row in rows:
        owner=queue_worker_state(row["worker_pid"],row["worker_creation"])
        if row["request_id"] is None:
            decision="missing_acknowledgement"
        elif owner not in ("gone","unowned"):
            decision="owner_"+owner
        elif backoff and row["attempts"] and (eligible:=recovery_eligible_at(
                row["selected_at"],row["attempts"])) is not None and eligible>now:
            decision="deferred_clock" if eligible-now>dt.timedelta(hours=2) else "deferred_cooldown"
        elif selected>=limit:
            decision="deferred_limit"
        else:
            decision="recoverable"
            selected+=1
        result.append({"task_id":row["id"],"state":row["state"],"decision":decision,
                       "recovery_attempts":row["attempts"] or 0,
                       "last_selected_at":row["selected_at"],"last_recovery_outcome":row["outcome"]})
        if backoff and row["attempts"]:
            result[-1]["eligible_at"]=recovery_eligible_at(row["selected_at"],row["attempts"]).isoformat()
    return result


def queue_recovery_plan(limit, reserve=False, backoff=False):
    """Preview without writes; reserve selected attempts before passive observation."""
    if not 1<=limit<=100:
        raise ValueError("Recovery limit out of range")
    if not DB.exists():
        return []
    with read_connection() as db:
        plan=queue_recovery_inventory(db,limit,backoff)
    if not reserve or not any(r["decision"]=="recoverable" for r in plan):
        return plan
    # Recompute under the same writer transaction that records selection.
    # Monotonic ordinals avoid dependence on wall-clock ordering and survive
    # a crash after selection. The watcher still arbitrates process ownership.
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS queue_recovery_attempts(
            task_id TEXT PRIMARY KEY, ordinal INTEGER NOT NULL UNIQUE,
            attempts INTEGER NOT NULL, selected_at TEXT NOT NULL,
            outcome TEXT NOT NULL)""")
        plan=queue_recovery_inventory(db,limit,backoff)
        ordinal=db.execute("SELECT COALESCE(MAX(ordinal),0) FROM queue_recovery_attempts").fetchone()[0]
        for item in plan:
            if item["decision"]!="recoverable": continue
            ordinal+=1
            stamp=utc()
            db.execute("""INSERT INTO queue_recovery_attempts VALUES(?,?,1,?,'selected')
                ON CONFLICT(task_id) DO UPDATE SET ordinal=excluded.ordinal,
                attempts=queue_recovery_attempts.attempts+1,
                selected_at=excluded.selected_at,outcome='selected'""",
                (item["task_id"],ordinal,stamp))
            item.update(recovery_attempts=item["recovery_attempts"]+1,last_selected_at=stamp,
                        last_recovery_outcome="selected",attempt_ordinal=ordinal)
            if backoff:
                item["eligible_at"]=recovery_eligible_at(stamp,item["recovery_attempts"]).isoformat()
    return plan


def record_queue_recovery_outcome(item,result):
    # Only the exact reservation may update the latest diagnostic. A stale
    # concurrent observer cannot overwrite a newer selection.
    ordinal=item.get("attempt_ordinal")
    if ordinal is None:
        return
    outcome="settled" if queue_recovery_settled([result]) else "unsettled"
    if result["delivery_pending_or_unknown"]:
        outcome="delivery_unconfirmed"
    with connection() as db:
        db.execute("""UPDATE queue_recovery_attempts SET outcome=?
            WHERE task_id=? AND ordinal=?""",(outcome,item["task_id"],ordinal))


def queue_recover(a):
    if not 1<=a.watch_timeout<=86400 or not 1<=a.parallel<=4:
        raise ValueError("Recovery timeout or concurrency out of range")
    plan=queue_recovery_plan(a.limit,reserve=a.apply)
    if not a.apply:
        emit({"mode":"preview","tasks":plan})
        return 0
    results=apply_queue_recovery(plan,a.watch_timeout,a.parallel)
    emit({"mode":"apply","tasks":plan,"results":results})
    return 0 if queue_recovery_settled(results) else 2

# Win32 creation-time containment for recovery-owned passive processes.
# The job is unnamed, non-inheritable, and never includes the supervisor.
class JobBasicLimits(C.Structure):
    _fields_ = [("PerProcessUserTimeLimit", C.c_int64),
                ("PerJobUserTimeLimit", C.c_int64),
                ("LimitFlags", W.DWORD),
                ("MinimumWorkingSetSize", C.c_size_t),
                ("MaximumWorkingSetSize", C.c_size_t),
                ("ActiveProcessLimit", W.DWORD),
                ("Affinity", C.c_size_t),
                ("PriorityClass", W.DWORD),
                ("SchedulingClass", W.DWORD)]


class JobIoCounters(C.Structure):
    _fields_ = [(name, C.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class JobExtendedLimits(C.Structure):
    _fields_ = [("BasicLimitInformation", JobBasicLimits),
                ("IoInfo", JobIoCounters),
                ("ProcessMemoryLimit", C.c_size_t),
                ("JobMemoryLimit", C.c_size_t),
                ("PeakProcessMemoryUsed", C.c_size_t),
                ("PeakJobMemoryUsed", C.c_size_t)]


class StartupInfo(C.Structure):
    _fields_ = [("cb", W.DWORD), ("lpReserved", W.LPWSTR),
                ("lpDesktop", W.LPWSTR), ("lpTitle", W.LPWSTR),
                ("dwX", W.DWORD), ("dwY", W.DWORD), ("dwXSize", W.DWORD),
                ("dwYSize", W.DWORD), ("dwXCountChars", W.DWORD),
                ("dwYCountChars", W.DWORD), ("dwFillAttribute", W.DWORD),
                ("dwFlags", W.DWORD), ("wShowWindow", W.WORD),
                ("cbReserved2", W.WORD), ("lpReserved2", C.c_void_p),
                ("hStdInput", W.HANDLE), ("hStdOutput", W.HANDLE),
                ("hStdError", W.HANDLE)]


class StartupInfoEx(C.Structure):
    _fields_ = [("StartupInfo", StartupInfo), ("lpAttributeList", C.c_void_p)]


class ProcessInformation(C.Structure):
    _fields_ = [("hProcess", W.HANDLE), ("hThread", W.HANDLE),
                ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD)]


K.CreateJobObjectW.argtypes = [C.c_void_p, W.LPCWSTR]
K.CreateJobObjectW.restype = W.HANDLE
K.SetInformationJobObject.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD]
K.SetInformationJobObject.restype = W.BOOL
K.InitializeProcThreadAttributeList.argtypes = [C.c_void_p, W.DWORD, W.DWORD,
                                                C.POINTER(C.c_size_t)]
K.InitializeProcThreadAttributeList.restype = W.BOOL
K.UpdateProcThreadAttribute.argtypes = [C.c_void_p, W.DWORD, C.c_size_t,
                                      C.c_void_p, C.c_size_t, C.c_void_p, C.c_void_p]
K.UpdateProcThreadAttribute.restype = W.BOOL
K.DeleteProcThreadAttributeList.argtypes = [C.c_void_p]
K.DeleteProcThreadAttributeList.restype = None
K.CreateProcessW.argtypes = [W.LPCWSTR, W.LPWSTR, C.c_void_p, C.c_void_p, W.BOOL,
                             W.DWORD, C.c_void_p, W.LPCWSTR,
                             C.POINTER(StartupInfoEx), C.POINTER(ProcessInformation)]
K.CreateProcessW.restype = W.BOOL


@contextmanager
def contained_process(cmd, *, env, capture_stdout=False, cwd=None, inherit_output=False,
                      expose_job=False, launch_state=None, control_input=False):
    """Own a passive process subtree; optionally stream stdout through a pipe.

    JOB_LIST assigns containment at creation. The job handle is never
    inheritable. Only the explicitly listed standard handles may be inherited.
    No raw observer output is written to disk.
    """
    if capture_stdout and inherit_output or control_input and not (capture_stdout and expose_job):
        raise ValueError("Conflicting output routes")
    job=K.CreateJobObjectW(None,None)
    if not job:
        raise C.WinError(C.get_last_error())
    attrs=None
    initialized=False
    pi=ProcessInformation()
    read_fd=write_fd=None
    null=None
    stream=None
    control_read=control_write=None
    control=None
    output_fds=[]
    try:
        limits=JobExtendedLimits()
        limits.BasicLimitInformation.LimitFlags=0x2000
        if not K.SetInformationJobObject(job,9,C.byref(limits),C.sizeof(limits)):
            raise C.WinError(C.get_last_error())
        count=2 if capture_stdout or inherit_output else 1
        size=C.c_size_t()
        K.InitializeProcThreadAttributeList(None,count,0,C.byref(size))
        if not size.value:
            raise C.WinError(C.get_last_error())
        attrs=C.create_string_buffer(size.value)
        if not K.InitializeProcThreadAttributeList(attrs,count,0,C.byref(size)):
            raise C.WinError(C.get_last_error())
        initialized=True
        jobs=(W.HANDLE*1)(job)
        if not K.UpdateProcThreadAttribute(attrs,0,0x0002000D,jobs,C.sizeof(jobs),None,None):
            raise C.WinError(C.get_last_error())
        startup=StartupInfoEx()
        startup.StartupInfo.cb=C.sizeof(startup)
        startup.lpAttributeList=C.cast(attrs,C.c_void_p)
        if capture_stdout:
            read_fd,write_fd=os.pipe()
            null=open(os.devnull,"r+b",buffering=0)
            os.set_inheritable(write_fd,True)
            os.set_inheritable(null.fileno(),True)
            write_handle=msvcrt.get_osfhandle(write_fd)
            null_handle=msvcrt.get_osfhandle(null.fileno())
            input_handle=null_handle
            if control_input:
                control_read,control_write=os.pipe()
                os.set_inheritable(control_read,True)
                input_handle=msvcrt.get_osfhandle(control_read)
                control=os.fdopen(control_write,"wb",buffering=0)
                control_write=None
            handles=(W.HANDLE*(3 if control_input else 2))(
                *((write_handle,null_handle,input_handle) if control_input else (write_handle,null_handle)))
            if not K.UpdateProcThreadAttribute(attrs,0,0x00020002,handles,C.sizeof(handles),None,None):
                raise C.WinError(C.get_last_error())
            startup.StartupInfo.dwFlags=0x100  # STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput=input_handle
            startup.StartupInfo.hStdOutput=write_handle
            startup.StartupInfo.hStdError=null_handle
            stream=os.fdopen(read_fd,"rb")
            read_fd=None
        elif inherit_output:
            # Explicit handle list; only this invocation's streams and NUL.
            null=open(os.devnull,"r+b",buffering=0)
            os.set_inheritable(null.fileno(),True)
            for fd in (1,2):
                copy=os.dup(fd)
                output_fds.append(copy)
                os.set_inheritable(copy,True)
            handles=(W.HANDLE*3)(msvcrt.get_osfhandle(null.fileno()),
                                  *(msvcrt.get_osfhandle(fd) for fd in output_fds))
            if not K.UpdateProcThreadAttribute(attrs,0,0x00020002,handles,C.sizeof(handles),None,None):
                raise C.WinError(C.get_last_error())
            startup.StartupInfo.dwFlags=0x100
            startup.StartupInfo.hStdInput,startup.StartupInfo.hStdOutput,startup.StartupInfo.hStdError=handles
        command=C.create_unicode_buffer(subprocess.list2cmdline(cmd))
        environment=C.create_unicode_buffer(chr(0).join(
            k+"="+v for k,v in sorted(env.items(),key=lambda kv:kv[0].upper()))+chr(0))
        flags=subprocess.CREATE_NO_WINDOW|0x00080000|0x00000400
        if launch_state is not None:launch_state["state"]="attempted"
        if not K.CreateProcessW(cmd[0],command,None,None,capture_stdout or inherit_output,flags,environment,
                                cwd,C.byref(startup),C.byref(pi)):
            error=C.get_last_error()
            if launch_state is not None:launch_state["state"]="failed"
            raise C.WinError(error)
        if launch_state is not None:launch_state["state"]="created"
        # Drop the parent's writer immediately so child exit produces EOF.
        if write_fd is not None:
            os.close(write_fd);write_fd=None
        if null is not None:
            null.close();null=None
        while output_fds:
            os.close(output_fds.pop())
        if control_read is not None:
            os.close(control_read);control_read=None
        yield (pi,stream,job,control) if control_input else ((pi,stream,job) if expose_job else (pi,stream))
    finally:
        if initialized:
            K.DeleteProcThreadAttributeList(attrs)
        # Kill all job members before closing the reader; a blocked reader
        # thread can then observe EOF, even if a descendant held the pipe.
        K.CloseHandle(job)
        if pi.hThread:
            K.CloseHandle(pi.hThread)
        if pi.hProcess:
            K.WaitForSingleObject(pi.hProcess,5000)
            K.CloseHandle(pi.hProcess)
        if write_fd is not None:os.close(write_fd)
        if read_fd is not None:os.close(read_fd)
        if null is not None:null.close()
        if stream is not None:stream.close()
        if control_read is not None:os.close(control_read)
        if control_write is not None:os.close(control_write)
        if control is not None:control.close()
        for fd in output_fds:os.close(fd)


class JobAccounting(C.Structure):
    _fields_=[("TotalUserTime",C.c_int64),("TotalKernelTime",C.c_int64),
              ("ThisPeriodTotalUserTime",C.c_int64),("ThisPeriodTotalKernelTime",C.c_int64),
              ("TotalPageFaultCount",W.DWORD),("TotalProcesses",W.DWORD),
              ("ActiveProcesses",W.DWORD),("TotalTerminatedProcesses",W.DWORD)]


K.QueryInformationJobObject.argtypes=[W.HANDLE,C.c_int,C.c_void_p,W.DWORD,C.c_void_p]
K.QueryInformationJobObject.restype=W.BOOL
K.TerminateJobObject.argtypes=[W.HANDLE,W.UINT]
K.TerminateJobObject.restype=W.BOOL
K.GetConsoleMode.argtypes=[W.HANDLE,C.POINTER(W.DWORD)]
K.GetConsoleMode.restype=W.BOOL


def require_owned_output():
    # CREATE_NO_WINDOW and console handles are not interchangeable. Qualify
    # redirected pipes/files (including NUL) rather than silently drop output.
    for fd in (1,2):
        handle=msvcrt.get_osfhandle(fd)
        if handle in (-1,-2) or not handle:
            raise InvocationError("owned_output_requires_redirection")
        mode=W.DWORD()
        if K.GetConsoleMode(handle,C.byref(mode)):
            raise InvocationError("owned_output_requires_redirection")


def job_active_count(job):
    info=JobAccounting()
    if not K.QueryInformationJobObject(job,1,C.byref(info),C.sizeof(info),None):
        raise C.WinError(C.get_last_error())
    return info.ActiveProcesses


def stop_owned_job(job,observation=None):
    """Only the live creator's private handle can reach this function."""
    if observation is not None:observation["issued"]=None
    if job_active_count(job):
        if not K.TerminateJobObject(job,130):
            raise C.WinError(C.get_last_error())
        if observation is not None:observation["issued"]=True
        deadline=time.monotonic()+5
        while job_active_count(job):
            if time.monotonic()>=deadline:
                raise OSError("Owned job cleanup not verified")
            time.sleep(.025)
        return True
    if observation is not None:observation["issued"]=False
    return False


def owned_cancel_decision(row):
    if row is None:return "unknown_task"
    if row["mode"]!="owned":return "not_owned"
    if row["ended"] is not None:return "settled"
    if row["state"] not in ("running","cancel_requested"):return "not_running"
    if queue_worker_state(row["worker_pid"],row["worker_creation"])!="live":
        return "owner_not_verified"
    if queue_worker_state(row["pid"],row["creation"])!="live":
        return "child_not_verified"
    return "already_requested" if row["state"]=="cancel_requested" else "eligible"


def cancel_owned(a):
    if not re.fullmatch(r"[a-f0-9]{32}",a.id):
        raise ValueError("Explicit task ID required")
    if not DB.exists():
        emit({"task_id":a.id,"decision":"unknown_task","mode":"request" if a.force else "preview"})
        return 2
    if not a.force:
        with read_connection() as db:
            row=db.execute("SELECT * FROM tasks WHERE id=?",(a.id,)).fetchone()
            decision=owned_cancel_decision(row)
    else:
        with connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT * FROM tasks WHERE id=?",(a.id,)).fetchone()
            decision=owned_cancel_decision(row)
            if decision=="eligible":
                changed=db.execute("""UPDATE tasks SET state='cancel_requested'
                    WHERE id=? AND mode='owned' AND ended IS NULL AND state='running'
                    AND worker_pid=? AND worker_creation=? AND pid=? AND creation=?""",
                    (a.id,row["worker_pid"],row["worker_creation"],row["pid"],row["creation"])).rowcount
                decision="requested" if changed==1 else "ownership_changed"
    emit({"task_id":a.id,"decision":decision,"mode":"request" if a.force else "preview",
          "termination_confirmed":False})
    return 0 if decision in ("eligible","requested","already_requested") else 2


def run_owned(a):
    """Opt-in native local tree, distinct from attached/persistent observers."""
    if a.agent not in ("fixture","claude","codex","copilot","opencode"):
        raise ValueError("Unsupported owned native adapter")
    a.mode="native"
    a.structured=a.turn_hooks=a.next_turn=False
    a.notify=(a.agent!="fixture") if a.notify is None else a.notify
    if routine_diagnostic(a) or os.environ.get("AGENT_NOTIFY_MUTE")=="1":
        a.notify=False
    if not a.args or a.args==["--"]:
        raise ValueError("Explicit one-shot arguments required")
    cwd=str(Path(a.cwd).resolve())
    if not Path(cwd).is_dir():raise ValueError("Working directory must exist")
    require_owned_output()
    tid=new_task(a,"owned")
    emit({"task_id":tid,"event":"registered","ownership":"local_job"},sys.stderr)
    stage="resolve_command"
    code=None
    launch_state={"state":"not_attempted"}
    cleanup=False
    cancelled=False
    try:
        cmd=command(a,tid)
        stage="owned_spawn"
        # Deliberately retain legacy wrapped behavior for native hooks.
        env=observer_environment(notify=a.notify)
        with contained_process(cmd,env=env,cwd=cwd,inherit_output=True,
                               expose_job=True,launch_state=launch_state) as (pi,_,job):
            stage="owned_register"
            creation=process_creation(pi.hProcess)
            mark_running(tid,pi.dwProcessId,creation)
            stage="owned_wait"
            with read_connection() as db:
                while True:
                    wait=K.WaitForSingleObject(pi.hProcess,250)
                    if wait==0:break
                    if wait!=258:raise C.WinError(C.get_last_error())
                    row=db.execute("SELECT mode,state,ended,pid,creation FROM tasks WHERE id=?",(tid,)).fetchone()
                    if (row is None or row["mode"]!="owned" or row["ended"] is not None
                            or row["pid"]!=pi.dwProcessId or row["creation"]!=creation):
                        raise ValueError("Owned execution registry changed")
                    if row["state"]=="cancel_requested":
                        # Natural root completion wins if already observable.
                        wait=K.WaitForSingleObject(pi.hProcess,0)
                        if wait==0:break
                        if wait!=258:raise C.WinError(C.get_last_error())
                        stage="owned_cancel"
                        cancelled=stop_owned_job(job)
                        break
            result=W.DWORD()
            if K.WaitForSingleObject(pi.hProcess,5000)!=0 or not K.GetExitCodeProcess(pi.hProcess,C.byref(result)):
                raise OSError("Owned root exit not verified")
            code=result.value
            stage="owned_cleanup"
            # Descendants may outlive root exit. This scope explicitly owns
            # them and must not report success before observed cleanup.
            stop_owned_job(job)
            cleanup=True
        # A force request can race natural root exit. Preserve an observed
        # non-cancellation root exit, even if lingering descendants were stopped.
        state="cancelled" if cancelled and code==130 else classify("native",code)
        effective=code
    except (KeyboardInterrupt,OSError,ValueError,sqlite3.Error) as exc:
        # Closing the private kill-on-close job is a fail-safe, not evidence
        # of the remote outcome or that all local processes were observed gone.
        may_have_launched=launch_state["state"] in ("attempted","created")
        state="monitor_interrupted" if may_have_launched else "infrastructure_failure"
        data=run_diagnostic(tid,stage,exc)
        try:
            event(tid,state,code,final=not may_have_launched or cleanup,
                  key="monitor_interrupted:owned" if may_have_launched and not cleanup else None)
        except (OSError,ValueError,sqlite3.Error):
            data["interruption_event_unverified"]=True
        effective=130 if isinstance(exc,KeyboardInterrupt) else 1
        emit({"task_id":tid,"state":state,"exit_code":code,"effective_exit_code":effective,
              "ownership":"local_job","tree_cleanup_verified":cleanup,
              "launch_observation":launch_state["state"],
              "retry_automatically":False,**data},sys.stderr)
        return effective
    # A delivery/receipt failure is not a failed process wait. Keep the known
    # result, but never claim that a failed event write committed.
    try:
        if not event(tid,state,code):
            raise ValueError("Owned terminal event was not claimed")
    except (OSError,ValueError,sqlite3.Error) as exc:
        data=run_diagnostic(tid,"owned_finalize",exc)
        emit({"task_id":tid,"state":state,"exit_code":code,"effective_exit_code":effective or 1,
              "ownership":"local_job","tree_cleanup_verified":True,
              "force_termination_issued":cancelled,"terminal_event_unverified":True,**data},sys.stderr)
        return effective or 1
    emit({"task_id":tid,"state":state,"exit_code":code,"effective_exit_code":effective,
          "ownership":"local_job","tree_cleanup_verified":True,
          "force_termination_issued":cancelled},sys.stderr)
    return effective


def exact_id(value):
    return isinstance(value,str) and re.fullmatch(r"[a-f0-9]{32}",value) is not None


def cooperative_row(db,tid):
    return db.execute("""SELECT t.*,c.request_id,c.phase,c.graceful_requested,
        c.graceful_claimed,c.graceful_ack,c.force_requested,c.force_claimed,
        c.observed_outcome,c.provider_outcome,c.wire_reason,c.local_exit,c.cleanup_verified,
        c.force_issued,c.control_verified
        FROM tasks t JOIN cooperative_turns c ON c.task_id=t.id WHERE t.id=?""",(tid,)).fetchone()


def turn_cancel_decision(row,rid,force=False):
    if row is None or row["mode"]!="acpx-owned":return "not_cooperative"
    if row["request_id"]!=rid:return "wrong_request"
    if row["ended"] is not None or row["phase"]=="terminal":return "settled"
    if queue_worker_state(row["worker_pid"],row["worker_creation"])!="live":return "owner_not_verified"
    if queue_worker_state(row["pid"],row["creation"])!="live":return "child_not_verified"
    if force and not row["graceful_claimed"]:return "graceful_not_attempted"
    field="force_requested" if force else "graceful_requested"
    return "already_requested" if row[field] else "eligible"


def cancel_turn(a):
    if not exact_id(a.id) or not exact_id(a.request_id):
        raise ValueError("Explicit task and request IDs required")
    request=a.graceful or a.force
    decision="not_cooperative"
    if DB.exists():
        # Missing table in an older database is not a request target. Preview
        # and refusal do not create or upgrade any schema.
        with read_connection() as db:
            exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cooperative_turns'").fetchone()
            if exists:
                decision=turn_cancel_decision(cooperative_row(db,a.id),a.request_id,a.force)
        if request and decision=="eligible":
            with connection() as db:
                db.execute("BEGIN IMMEDIATE")
                row=cooperative_row(db,a.id)
                decision=turn_cancel_decision(row,a.request_id,a.force)
                if decision=="eligible":
                    column="force_requested" if a.force else "graceful_requested"
                    changed=db.execute(f"""UPDATE cooperative_turns SET {column}=?
                        WHERE task_id=? AND request_id=? AND phase<>'terminal' AND {column} IS NULL""",
                        (utc(),a.id,a.request_id)).rowcount
                    decision="requested" if changed==1 else "ownership_changed"
    emit({"task_id":a.id,"request_id":a.request_id,"decision":decision,
          "mode":"force" if a.force else "graceful" if a.graceful else "preview",
          "termination_confirmed":False})
    return 0 if decision in ("eligible","requested","already_requested") else 2


def turn_owner(db,tid,rid,owner):
    row=cooperative_row(db,tid)
    if (row is None or row["mode"]!="acpx-owned" or row["ended"] is not None
            or row["request_id"]!=rid or
            (row["worker_pid"],row["worker_creation"],row["pid"],row["creation"])!=owner):
        raise ValueError("Cooperative owner changed")
    return row


def claim_turn_action(tid,rid,owner):
    """Claim before pipe write or force. A lost owner never retries a claim."""
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row=turn_owner(db,tid,rid,owner)
        if row["phase"]=="terminal":return None
        for action in ("graceful","force"):
            requested,claimed=action+"_requested",action+"_claimed"
            if row[requested] and not row[claimed]:
                if action=="force" and not row["graceful_claimed"]:
                    raise ValueError("Force without graceful claim")
                db.execute(f"UPDATE cooperative_turns SET {claimed}=? WHERE task_id=?",(utc(),tid))
                return action
    return None


def terminal_evidence(frame):
    """Allowlist the control protocol, not arbitrary provider text."""
    fields={"type","requestId","outcome","cancellationRequested","providerCancellationConfirmed",
            "promptObserved","toolEvents","shutdown","promptCount","terminalWireCount",
            "terminalWireReason","wireCancelCount"}
    if set(frame)!=fields:raise ValueError("Invalid terminal inventory")
    for key in ("cancellationRequested","providerCancellationConfirmed","promptObserved"):
        if type(frame[key]) is not bool:raise ValueError("Invalid terminal flag")
    for key in ("toolEvents","promptCount","terminalWireCount","wireCancelCount"):
        if type(frame[key]) is not int or not 0<=frame[key]<=1000000:
            raise ValueError("Invalid terminal counter")
    outcome=frame["outcome"]
    if outcome not in ("completed","provider_cancelled","cancelled_before_dispatch","failed","unknown"):
        raise ValueError("Invalid terminal outcome")
    reason=frame["terminalWireReason"]
    # Do not persist arbitrary provider stop strings.
    if reason not in (None,"end_turn","cancelled","max_tokens","max_turn_requests","refusal"):
        reason=None
    if frame["providerCancellationConfirmed"]!=(outcome=="provider_cancelled"):
        raise ValueError("Conflicting cancellation proof")
    if frame["shutdown"] not in ("not_started","completed","unverified"):
        raise ValueError("Invalid shutdown")
    if frame["toolEvents"] or frame["shutdown"]=="unverified":
        return "unknown",None
    if outcome in ("completed","provider_cancelled"):
        expected="end_turn" if outcome=="completed" else "cancelled"
        if (frame["promptCount"]!=1 or frame["terminalWireCount"]!=1 or reason!=expected
                or frame["shutdown"]!="completed"):
            raise ValueError("Uncorrelated terminal outcome")
    elif outcome=="cancelled_before_dispatch":
        if (not frame["cancellationRequested"] or frame["promptObserved"] or frame["promptCount"] or
                frame["terminalWireCount"] or frame["wireCancelCount"]):
            raise ValueError("Dispatch evidence conflicts with cancellation")
    elif outcome=="failed":
        # Runtime failure without correlated terminal proof is not an agent failure.
        outcome="unknown"
    return outcome,reason


def accept_turn_frame(tid,rid,owner,frame):
    if not isinstance(frame,dict) or frame.get("requestId")!=rid:
        raise ValueError("Wrong control identity")
    kind=frame.get("type")
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row=turn_owner(db,tid,rid,owner)
        if row["phase"]=="terminal":raise ValueError("Frame after terminal")
        if kind in ("admitted","prompt_dispatched","prompt_observed"):
            if set(frame)!={"type","requestId"}:raise ValueError("Invalid control frame")
            if kind=="admitted":
                if row["phase"]!="registered":raise ValueError("Duplicate admission")
                phase="admitted"
            else:
                if row["phase"] not in ("admitted","dispatched"):raise ValueError("Dispatch before admission")
                phase="dispatched"
            db.execute("UPDATE cooperative_turns SET phase=? WHERE task_id=?",(phase,tid))
        elif kind=="cancel_receipt":
            if (set(frame)!={"type","requestId","decision","terminationConfirmed"} or
                    frame["terminationConfirmed"] is not False or
                    frame["decision"] not in ("requested","already_requested","settled") or
                    not row["graceful_claimed"]):
                raise ValueError("Invalid cancellation receipt")
            if frame["decision"] in ("requested","already_requested"):
                db.execute("UPDATE cooperative_turns SET graceful_ack=coalesce(graceful_ack,?) WHERE task_id=?",(utc(),tid))
        elif kind=="terminal":
            outcome,reason=terminal_evidence(frame)
            if frame["cancellationRequested"] and not row["graceful_claimed"]:
                raise ValueError("Unclaimed cancellation")
            if outcome!="unknown" and row["phase"]=="registered":
                raise ValueError("Terminal before admission")
            db.execute("""UPDATE cooperative_turns SET phase='terminal',observed_outcome=?,wire_reason=?
                WHERE task_id=?""",(outcome,reason,tid))
        else:
            raise ValueError("Unrecognized control frame")


def cooperative_io(reader,writer,initial):
    def unique_pairs(pairs):
        value={}
        for key,item in pairs:
            if key in value:raise ValueError("Duplicate control key")
            value[key]=item
        return value
    incoming=thread_queue.Queue(maxsize=32)
    outgoing=thread_queue.Queue(maxsize=2)
    failures=[]
    outgoing.put_nowait(initial)
    def read_frames():
        try:
            while True:
                line=reader.readline(4097)
                if not line:break
                if len(line)>4096 or not line.endswith(b"\n"):
                    raise ValueError("Invalid bridge frame size")
                incoming.put_nowait(json.loads(line,object_pairs_hook=unique_pairs))
        except (OSError,ValueError,thread_queue.Full):
            failures.append("read")
    def write_frames():
        try:
            while True:
                value=outgoing.get()
                if value is None:return
                raw=(json.dumps(value,ensure_ascii=False)+"\n").encode("utf-8")
                while raw:
                    n=writer.write(raw)
                    if not n:raise OSError("Control pipe closed")
                    raw=raw[n:]
        except (OSError,ValueError):
            failures.append("write")
    threads=[threading.Thread(target=read_frames,daemon=True),
             threading.Thread(target=write_frames,daemon=True)]
    for thread in threads:thread.start()
    return incoming,outgoing,failures,threads


def drain_turn_frames(incoming,tid,rid,owner):
    while True:
        try:frame=incoming.get_nowait()
        except thread_queue.Empty:return
        accept_turn_frame(tid,rid,owner,frame)


def cooperative_result(outcome,code,forced):
    consistent=(outcome=="completed" and code==0 or
                outcome in ("provider_cancelled","cancelled_before_dispatch") and code==130)
    state=("process_succeeded" if outcome=="completed" else "cancelled") if consistent else (
        "cancelled" if forced and code==130 else "agent_outcome_unknown")
    effective=0 if state=="process_succeeded" else 130 if state=="cancelled" else code or 1
    return state,effective,consistent


def run_cooperative(a):
    """Restricted isolated text-only turn. No arbitrary existing session."""
    if a.agent not in ("fixture","copilot") or not 1<=a.timeout<=86400:
        raise ValueError("Unsupported cooperative adapter or timeout")
    if not Path(a.cwd).is_dir():raise ValueError("Project label must be an existing directory")
    with a.file.open("rb") as stream:raw=stream.read(256*1024+1)
    if len(raw)>256*1024:raise ValueError("Prompt exceeds size limit")
    text=raw.decode("utf-8-sig")
    if not text.strip():raise ValueError("Empty prompt")
    package=Path(exe("acpx.cmd")).parent/"node_modules/acpx"
    meta=json.loads((package/"package.json").read_text(encoding="utf-8"))
    bridge=ROOT/"bin/agent_notify_acpx.mjs"
    if (meta.get("name")!="acpx" or meta.get("version") not in ("0.23.0","0.24.0")
            or not bridge.is_file() or not (package/"dist/runtime.js").is_file()):
        raise ValueError("Qualified bridge and ACPX package required")
    if a.agent=="fixture" and not (ROOT/"experiments/acpx-turn-cancellation/fixture.mjs").is_file():
        raise ValueError("Fixture available only in source checkout")
    node=exe("node.exe")
    a.notify=(a.agent!="fixture") if a.notify is None else a.notify
    if os.environ.get("AGENT_NOTIFY_MUTE")=="1":a.notify=False
    rid=uuid.uuid4().hex
    tid=new_task(a,"acpx-owned",request_id=rid)
    with Handle(os.getpid(),query_image=False) as h:owner=(os.getpid(),h.creation)
    emit({"task_id":tid,"request_id":rid,"event":"registered","ownership":"local_job",
          "isolated_workspace":True,"receipt_only":True},sys.stderr)
    # Runtime store can contain provider-managed history. Keep it disposable
    # and separate from the task registry, never publish or print it.
    import tempfile
    code=None
    cleanup=False
    forced=False
    force_observation={"issued":False}
    stage="cooperative_spawn"
    launch_state={"state":"not_attempted"}
    try:
        with tempfile.TemporaryDirectory(prefix="notifier-owned-turn-") as directory:
            cmd=[node,str(bridge),str(package),directory,a.agent,str(a.timeout*1000)]
            with contained_process(cmd,env=observer_environment(notify=a.notify),cwd=directory,
                    capture_stdout=True,expose_job=True,control_input=True,launch_state=launch_state) as (pi,reader,job,writer):
                creation=process_creation(pi.hProcess)
                mark_running(tid,pi.dwProcessId,creation)
                owner=(*owner,pi.dwProcessId,creation)
                stage="cooperative_wait"
                incoming,outgoing,failures,threads=cooperative_io(reader,writer,
                    {"type":"start","requestId":rid,"text":text})
                try:
                    terminal_seen_at=None
                    while True:
                        wait=K.WaitForSingleObject(pi.hProcess,250)
                        drain_turn_frames(incoming,tid,rid,owner)
                        if wait==0:break
                        if wait!=258:raise C.WinError(C.get_last_error())
                        if failures:raise OSError("Cooperative pipe interrupted")
                        with read_connection() as db:
                            row=turn_owner(db,tid,rid,owner)
                        if row["phase"]=="terminal":
                            terminal_seen_at=terminal_seen_at or time.monotonic()
                            if time.monotonic()-terminal_seen_at>10:
                                raise OSError("Bridge exit after terminal observation unverified")
                            continue
                        pending=any(row[name+"_requested"] and not row[name+"_claimed"]
                                    for name in ("graceful","force"))
                        action=claim_turn_action(tid,rid,owner) if pending else None
                        if action=="graceful":
                            outgoing.put_nowait({"type":"cancel","requestId":rid})
                        elif action=="force":
                            # Terminal evidence observed before escalation wins.
                            drain_turn_frames(incoming,tid,rid,owner)
                            with read_connection() as db:
                                row=turn_owner(db,tid,rid,owner)
                            if row["phase"]!="terminal" and K.WaitForSingleObject(pi.hProcess,0)==258:
                                forced=stop_owned_job(job,force_observation)
                                break
                    stage="cooperative_cleanup"
                    result=W.DWORD()
                    if K.WaitForSingleObject(pi.hProcess,5000)!=0 or not K.GetExitCodeProcess(pi.hProcess,C.byref(result)):
                        raise OSError("Bridge exit unverified")
                    code=result.value
                    stop_owned_job(job)
                    cleanup=True
                    threads[0].join(5)
                    if threads[0].is_alive():raise OSError("Bridge output drain unverified")
                    drain_turn_frames(incoming,tid,rid,owner)
                    if failures:raise OSError("Cooperative pipe interrupted")
                finally:
                    try:outgoing.put_nowait(None)
                    except thread_queue.Full:pass
            for thread in threads:thread.join(2)
            if any(thread.is_alive() for thread in threads):
                raise OSError("Bridge thread cleanup unverified")
        stage="cooperative_finalize"
        with connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=turn_owner(db,tid,rid,owner)
            outcome=row["observed_outcome"] or "unknown"
            provider_outcome="not_dispatched" if outcome=="cancelled_before_dispatch" else outcome
            db.execute("""UPDATE cooperative_turns SET phase='terminal',provider_outcome=?,
                local_exit=?,cleanup_verified=1,force_issued=?,control_verified=?
                WHERE task_id=?""",(provider_outcome,code,int(forced),int(row["observed_outcome"] is not None),tid))
        state,effective,consistent=cooperative_result(outcome,code,forced)
        if not event(tid,state,code):
            raise ValueError("Cooperative terminal event unverified")
        emit({"task_id":tid,"request_id":rid,"state":state,"provider_outcome":provider_outcome,"turn_outcome":outcome,
              "exit_code":code,"effective_exit_code":effective,"tree_cleanup_verified":True,
              "force_termination_issued":forced,"terminal_consistent":consistent},sys.stderr)
        return effective
    except (OSError,ValueError,sqlite3.Error,KeyboardInterrupt,thread_queue.Full) as exc:
        data=run_diagnostic(tid,stage,exc)
        if cleanup:
            try:
                with connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    row=turn_owner(db,tid,rid,owner)
                    observed_force=force_observation["issued"]
                    db.execute("""UPDATE cooperative_turns SET local_exit=?,cleanup_verified=1,force_issued=?
                        WHERE task_id=?""",(code,None if observed_force is None else int(observed_force),tid))
            except (OSError,ValueError,sqlite3.Error):
                data["cleanup_persistence_unverified"]=True
        # Preserve evidence already committed by the owner; never invent
        # completion from job closure, and do not replay a possibly sent prompt.
        try:
            event(tid,"monitor_interrupted",code,final=False,key="monitor_interrupted:cooperative")
        except (OSError,ValueError,sqlite3.Error):
            data["interruption_event_unverified"]=True
        effective=130 if isinstance(exc,KeyboardInterrupt) else 1
        emit({"task_id":tid,"request_id":rid,"state":"monitor_interrupted",
              "exit_code":code,"effective_exit_code":effective,"tree_cleanup_verified":cleanup,
              "force_termination_issued":force_observation["issued"],"retry_automatically":False,**data},sys.stderr)
        return effective


def reconciliation_hash(kind, row, evidence):
    # A review precondition, not an authentication token. Bind to the exact
    # local database and snapshot; never print project or raw event data.
    raw=json.dumps([str(DB.resolve()),kind,dict(row),evidence],sort_keys=True,
                   ensure_ascii=True,separators=(",",":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verified_cooperative_recovery(turn):
    """Reuse only the final evidence previously committed by the owner."""
    if turn is None or turn["phase"]!="terminal" or turn["cleanup_verified"]!=1:
        return None
    outcome=turn["provider_outcome"]
    observed=turn["observed_outcome"]
    code=turn["local_exit"]
    force=turn["force_issued"]
    control=turn["control_verified"]
    if type(code) is not int or not 0<=code<=0xffffffff or force not in (0,1):
        return None
    if force and not turn["force_claimed"]:
        return None
    if outcome=="unknown":
        if not ((control==0 and observed is None and turn["wire_reason"] is None) or
                (control==1 and observed=="unknown")):
            return None
    else:
        expected={"completed":("completed","end_turn"),
                  "provider_cancelled":("provider_cancelled","cancelled"),
                  "not_dispatched":("cancelled_before_dispatch",None)}.get(outcome)
        if expected is None or control!=1 or (observed,turn["wire_reason"])!=expected:
            return None
        if outcome=="not_dispatched" and not turn["graceful_claimed"]:
            return None
    state,_,_=cooperative_result(observed or "unknown",code,bool(force))
    return state,code,outcome


def monitor_reconciliation(db,tid):
    result={"kind":"monitor","task_id":tid,"decision":"unknown_task","changed":False}
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"tasks","events"}<=tables:
        result["decision"]="missing_registry_evidence"
        return result
    row=db.execute("SELECT * FROM tasks WHERE id=?",(tid,)).fetchone()
    if row is None:return result
    if row["ended"] is not None:
        result["decision"]="settled"
        return result
    if row["mode"] not in ("native","acpx","attach","owned","acpx-owned"):
        result["decision"]="requires_specialized_recovery"
        return result
    if row["state"] not in ("starting","running","cancel_requested"):
        result["decision"]="unexpected_monitor_state"
        return result
    owner=queue_worker_state(row["worker_pid"],row["worker_creation"])
    child=observed_child_identity(row["pid"],row["creation"])
    result.update(worker_identity=owner,child_identity=child,provider_outcome="unknown",
                  retry_automatically=False,monitor_only=True)
    if owner!="gone":
        result["decision"]="owner_"+owner
        return result
    if child not in ("gone","not_registered"):
        result["decision"]="child_"+child
        return result
    if child=="not_registered" and row["state"]!="starting":
        result["decision"]="inconsistent_child_registration"
        return result
    # Any existing unsuffixed process terminal is a contradiction when
    # ended is NULL; never rewrite such a record on a reconciliation guess.
    events=[dict(r) for r in db.execute("SELECT * FROM events WHERE task_id=? ORDER BY kind",(tid,))]
    if row["exit_code"] is not None or any(e["kind"] in PROCESS_EVENTS or
            e["kind"].endswith(":reconciled") for e in events):
        result["decision"]="conflicting_terminal_evidence"
        return result
    turn=None
    if row["mode"]=="acpx-owned":
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cooperative_turns'").fetchone():
            turn=db.execute("SELECT * FROM cooperative_turns WHERE task_id=?",(tid,)).fetchone()
        if turn is None:
            result["decision"]="missing_cooperative_evidence"
            return result
    recovered=verified_cooperative_recovery(turn)
    if turn is not None and turn["provider_outcome"] is not None and recovered is None:
        result["decision"]="conflicting_cooperative_evidence"
        return result
    state,code,outcome=recovered or ("monitor_interrupted",None,"unknown")
    result.update(decision="eligible",proposed_state=state,local_exit=code,provider_outcome=outcome,
                  evidence="verified_owner_receipt" if recovered else "departed_monitor_identity",
                  review_hash=reconciliation_hash("monitor",row,{"events":events,"turn":dict(turn) if turn else None}))
    return result


def native_reconciliation(db,sid):
    result={"kind":"native","session_id":sid,"decision":"unknown_session","changed":False}
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "native_sessions" not in tables:
        result["decision"]="missing_registry_evidence"
        return result
    row=db.execute("SELECT * FROM native_sessions WHERE id=?",(sid,)).fetchone()
    if row is None:return result
    result.update(agent=row["agent"],sequence=row["sequence"],active_flag=bool(row["active"]))
    if row["active"]==0:
        result["decision"]="already_inactive"
        return result
    if row["active"]!=1 or type(row["sequence"]) is not int or row["sequence"]<1:
        result["decision"]="conflicting_native_evidence"
        return result
    if not {"native_turn_ids","native_events"}<=tables:
        result["decision"]="missing_registry_evidence"
        return result
    # This is repair of an inconsistent persisted lifecycle flag, not
    # retirement of an external session based on elapsed time or a PID.
    if row["agent"] not in native.STABLE_TURN_AGENTS or not exact_id(row["token"]):
        result["decision"]="unbound_native_identity"
        return result
    mapping=[dict(r) for r in db.execute("""SELECT identity,sequence FROM native_turn_ids
        WHERE session=? AND sequence=? ORDER BY identity""",(sid,row["sequence"]))]
    if mapping!=[{"identity":row["token"],"sequence":row["sequence"]}]:
        result["decision"]="ambiguous_native_identity"
        return result
    events=[dict(r) for r in db.execute("""SELECT * FROM native_events
        WHERE session=? AND turn=? ORDER BY kind""",(sid,str(row["sequence"])))]
    terminals=[e for e in events if e["kind"] in native.TERMINAL]
    if not terminals:
        result["decision"]="no_current_terminal_evidence"
        return result
    if len(terminals)!=1 or terminals[0]["observed"]!=row["updated"]:
        result["decision"]="conflicting_native_evidence"
        return result
    result.update(decision="eligible",recorded_terminal_kind=terminals[0]["kind"],
                  review_hash=reconciliation_hash("native",row,{"mapping":mapping,"events":events}),
                  session_liveness="unknown",provider_outcome="not_inferred")
    return result


@contextmanager
def reconciliation_write():
    # No DDL or state-directory creation on refused/stale operations.
    db=sqlite3.connect(DB.as_uri()+"?mode=rw",uri=True,timeout=15)
    db.row_factory=sqlite3.Row
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def reconcile(a):
    if not exact_id(a.id) or a.expect is not None and not re.fullmatch(r"[a-f0-9]{64}",a.expect):
        raise ValueError("Explicit identity and review hash required")
    if a.apply!=(a.expect is not None):
        raise ValueError("Apply requires exact reviewed snapshot")
    assess=monitor_reconciliation if a.kind=="monitor" else native_reconciliation
    if not DB.exists():
        emit({"kind":a.kind,"id":a.id,"decision":"missing_database","changed":False})
        return 2 if a.apply else 0
    with read_connection() as db:
        db.execute("BEGIN")
        result=assess(db,a.id)
    if not a.apply:
        emit(result)
        return 0
    if result["decision"]!="eligible" or result["review_hash"]!=a.expect:
        result["apply_decision"]="refused_or_stale"
        emit(result)
        return 2
    with reconciliation_write() as db:
        result=assess(db,a.id)
        if result["decision"]!="eligible" or result["review_hash"]!=a.expect:
            result["apply_decision"]="refused_or_stale"
        elif a.kind=="monitor":
            db.execute("""CREATE TABLE IF NOT EXISTS monitor_reconciliations(
                task_id TEXT PRIMARY KEY,review_hash TEXT NOT NULL,reconciled TEXT NOT NULL,
                previous_state TEXT NOT NULL,worker_identity TEXT NOT NULL,child_identity TEXT NOT NULL,
                evidence TEXT NOT NULL,provider_outcome TEXT NOT NULL)""")
            row=db.execute("SELECT * FROM tasks WHERE id=?",(a.id,)).fetchone()
            stamp=utc()
            db.execute("INSERT INTO monitor_reconciliations VALUES(?,?,?,?,?,?,?,?)",
                       (a.id,a.expect,stamp,row["state"],result["worker_identity"],result["child_identity"],
                        result["evidence"],result["provider_outcome"]))
            # Quiet retrospective event: never retry a claimed toast or
            # manufacture a new notification from old history.
            key=result["proposed_state"]+":reconciled"
            db.execute("INSERT INTO events VALUES(?,?,?,'muted')",(a.id,key,stamp))
            changed=db.execute("""UPDATE tasks SET state=?,ended=?,exit_code=?
                WHERE id=? AND ended IS NULL AND worker_pid=? AND worker_creation=?
                AND pid IS ? AND creation IS ?""",(result["proposed_state"],stamp,result["local_exit"],
                a.id,row["worker_pid"],row["worker_creation"],row["pid"],row["creation"])).rowcount
            if changed!=1:raise ValueError("Monitor ownership changed")
            result.update(changed=True,apply_decision="monitor_closed",notification_sent=False)
        else:
            db.execute("""CREATE TABLE IF NOT EXISTS native_reconciliations(
                session_id TEXT NOT NULL,sequence INTEGER NOT NULL,review_hash TEXT NOT NULL,
                reconciled TEXT NOT NULL,recorded_terminal_kind TEXT NOT NULL,
                PRIMARY KEY(session_id,sequence))""")
            db.execute("INSERT INTO native_reconciliations VALUES(?,?,?,?,?)",
                       (a.id,result["sequence"],a.expect,utc(),result["recorded_terminal_kind"]))
            changed=db.execute("UPDATE native_sessions SET active=0 WHERE id=? AND sequence=? AND active=1",
                               (a.id,result["sequence"])).rowcount
            if changed!=1:raise ValueError("Native sequence changed")
            result.update(changed=True,apply_decision="recorded_terminal_flag_repaired",notification_sent=False)
    emit(result)
    return 0 if result["changed"] else 2


def native_interruption_plan(a):
    if not 1<=a.limit<=1000:raise ValueError("Invalid plan limit")
    result=[]
    total=0
    if DB.exists():
        with read_connection() as db:
            db.execute("BEGIN")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_sessions'").fetchone():
                total=db.execute("SELECT count(*) FROM native_sessions WHERE active=1").fetchone()[0]
                ids=[r[0] for r in db.execute("SELECT id FROM native_sessions WHERE active=1 ORDER BY updated,id LIMIT ?",(a.limit,))]
                result=[native_reconciliation(db,sid) for sid in ids]
    emit({"sessions":result,"total_active_records":total,"truncated":len(result)<total,
          "changed":False,"session_liveness":"not_established"})
    return 0


def interruption_plan(a):
    # Read-only assessment; not permission to settle a task or infer provider outcome.
    result=[]
    total=0
    if not 1<=a.limit<=1000:raise ValueError("Invalid interruption plan limit")
    if DB.exists():
        with read_connection() as db:
            db.execute("BEGIN")
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "tasks" in tables:
                total=db.execute("SELECT count(*) FROM tasks WHERE ended IS NULL").fetchone()[0]
                for row in db.execute("SELECT * FROM tasks WHERE ended IS NULL ORDER BY started,id LIMIT ?",(a.limit,)):
                    worker=queue_worker_state(row["worker_pid"],row["worker_creation"])
                    child=observed_child_identity(row["pid"],row["creation"])
                    decision=("owner_live" if worker=="live" else
                              "owner_unverified" if worker!="gone" else
                              "child_live" if child=="live" else
                              "child_unverified" if child=="unknown" else
                              "interrupted_outcome_unknown")
                    entry={"task_id":row["id"],"mode":row["mode"],"stored_state":row["state"],
                           "worker_identity":worker,"child_identity":child,"decision":decision,
                           "retry_automatically":False}
                    if row["mode"]=="acpx-owned" and "cooperative_turns" in tables:
                        turn=cooperative_row(db,row["id"])
                        if turn is not None:
                            entry["cooperative_evidence"]={k:turn[k] for k in (
                                "phase","observed_outcome","provider_outcome","local_exit",
                                "cleanup_verified","control_verified","graceful_claimed","force_claimed","force_issued")}
                    if "events" in tables:
                        review=monitor_reconciliation(db,row["id"])
                        entry["reconciliation_decision"]=review["decision"]
                        if review["decision"]=="eligible":
                            entry["reconciliation_evidence"]=review["evidence"]
                    result.append(entry)
            native_active=db.execute("SELECT count(*) FROM native_sessions WHERE active=1").fetchone()[0] if "native_sessions" in tables else 0
    else:native_active=0
    emit({"tasks":result,"total_unsettled":total,"truncated":len(result)<total,
          "active_native_session_records":native_active,"changed":False})
    return 0


def run_contained_watcher(cmd, *, env, timeout):
    """Wait for a recovery-owned observer; no inherited standard handles."""
    with contained_process(cmd,env=env) as (pi,_):
        deadline=time.monotonic()+timeout
        while True:
            remaining=deadline-time.monotonic()
            if remaining<=0:
                raise subprocess.TimeoutExpired(cmd,timeout)
            result=K.WaitForSingleObject(pi.hProcess,min(500,max(1,int(remaining*1000))))
            if result==0:
                break
            if result!=258:
                raise C.WinError(C.get_last_error())
        code=W.DWORD()
        if not K.GetExitCodeProcess(pi.hProcess,C.byref(code)):
            raise C.WinError(C.get_last_error())
        return subprocess.CompletedProcess(cmd,code.value)


def apply_queue_recovery(plan,watch_timeout,parallel):
    # Only queue-watch; ownership is arbitrated by queue_claim.
    def observe(item):
        tid=item["task_id"]
        try:
            child=run_contained_watcher([sys.executable,"-B",str(Path(__file__).resolve()),
                                        "queue-watch",tid,"--watch-timeout",str(watch_timeout)],
                                       env=queue_environment(True),timeout=watch_timeout+90)
            result=child.returncode
        except (OSError,subprocess.TimeoutExpired):
            result=None
        with read_connection() as db:
            row=db.execute("SELECT state,ended FROM tasks WHERE id=?",(tid,)).fetchone()
            claimed=db.execute("SELECT 1 FROM events WHERE task_id=? AND delivery='claimed' LIMIT 1",(tid,)).fetchone()
        observation={"task_id":tid,"watcher_exit":result,
                     "state":row["state"] if row else "missing",
                     "ended":bool(row and row["ended"]),
                     "delivery_pending_or_unknown":bool(claimed)}
        record_queue_recovery_outcome(item,observation)
        return observation
    eligible=[item for item in plan if item["decision"]=="recoverable"]
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        results=list(pool.map(observe,eligible))
    return results

def queue_recovery_settled(results):
    terminal={"turn_completed","turn_failed","turn_stopped","cancelled"}
    return all(r["watcher_exit"]==0 and r["ended"] and r["state"] in terminal
               and not r["delivery_pending_or_unknown"] for r in results)

def observer_recovery_decision(db,row):
    if not db.execute("SELECT 1 FROM scoped_observers WHERE task_id=? AND agent=?",(row["id"],row["agent"])).fetchone():
        return "not_scoped"
    if not db.execute("""SELECT 1 FROM scoped_observer_events o
        JOIN native_events n ON n.session=o.session AND n.turn=o.turn AND n.kind=o.kind
        WHERE o.task_id=? AND n.delivery='suppressed-owner' LIMIT 1""",(row["id"],)).fetchone():
        return "no_suppressed_evidence"
    if row["ended"] is not None:
        return "settled"
    owner=queue_worker_state(row["worker_pid"],row["worker_creation"])
    child=queue_worker_state(row["pid"],row["creation"])
    if owner!="gone": return "owner_"+owner
    if child!="gone": return "child_"+child
    return "recoverable_interruption"

def observer_recover(a):
    if not re.fullmatch(r"[a-f0-9]{32}",a.id):
        raise ValueError("Explicit task ID required")
    with read_connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scoped_observer_events'").fetchone():
            emit({"task_id":a.id,"decision":"no_scoped_evidence"}); return 0 if not a.apply else 2
        row=db.execute("SELECT * FROM tasks WHERE id=?",(a.id,)).fetchone()
        if row is None: raise ValueError("Unknown task")
        decision=observer_recovery_decision(db,row)
    if not a.apply:
        emit({"mode":"preview","task_id":a.id,"decision":decision})
        return 0
    # Recheck identities under the transaction that claims the notification.
    # Report monitoring interruption, never infer the child's exit result.
    claimed=event(a.id,"monitor_interrupted",guard=lambda db,row:
                  observer_recovery_decision(db,row)=="recoverable_interruption") if decision=="recoverable_interruption" else False
    emit({"mode":"apply","task_id":a.id,"decision":decision,"claimed_interruption":bool(claimed)})
    return 0 if claimed or decision=="settled" else 2

def observer_recovery_plan(limit):
    if not 1<=limit<=100:
        raise ValueError("Recovery limit out of range")
    if not DB.exists(): return []
    result=[]
    with read_connection() as db:
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"tasks","scoped_observers","scoped_observer_events","native_events"}<=tables:
            return []
        rows=db.execute("""SELECT t.* FROM tasks t JOIN scoped_observers o ON o.task_id=t.id
            WHERE t.ended IS NULL ORDER BY t.started,t.id""").fetchall()
        selected=0
        for row in rows:
            decision=observer_recovery_decision(db,row)
            if decision=="recoverable_interruption":
                if selected>=limit: decision="deferred_limit"
                else: selected+=1
            result.append({"task_id":row["id"],"state":row["state"],"decision":decision})
    return result

def cycle_begin():
    # A single bounded summary, not an ever-growing execution log.
    # No task paths, prompts, raw journal events, or exception text.
    with Handle(os.getpid()) as worker, connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS recovery_cycle_status(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            cycle_id TEXT NOT NULL, started TEXT NOT NULL, finished TEXT,
            worker_pid INTEGER NOT NULL, worker_creation TEXT NOT NULL,
            status TEXT NOT NULL, summary TEXT NOT NULL)""")
        row=db.execute("SELECT * FROM recovery_cycle_status WHERE singleton=1").fetchone()
        if row and row["status"]=="running" and queue_worker_state(
                row["worker_pid"],row["worker_creation"])!="gone":
            return None
        cid=uuid.uuid4().hex
        db.execute("""INSERT OR REPLACE INTO recovery_cycle_status
            VALUES(1,?,?,NULL,?,?,'running','{}')""",(cid,utc(),os.getpid(),worker.creation))
        return cid


def cycle_finish(cid,status,result):
    summary={}
    for name in ("queued","scoped"):
        counts={}
        for item in result.get(name,[]):
            key=item["decision"]
            counts[key]=counts.get(key,0)+1
        summary[name]=counts
    for name in ("queued_results","scoped_results"):
        rows=result.get(name,[])
        summary[name]={"total":len(rows),"ended":sum(bool(r["ended"]) for r in rows),
                       "unconfirmed":sum(bool(r["delivery_pending_or_unknown"]) for r in rows)}
    with connection() as db:
        db.execute("""UPDATE recovery_cycle_status SET finished=?,status=?,summary=?
            WHERE singleton=1 AND cycle_id=?""",(utc(),status,json.dumps(summary),cid))


def recovery_health(a):
    result={"last_cycle":None}
    if DB.exists():
        with read_connection() as db:
            exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recovery_cycle_status'").fetchone()
            row=db.execute("SELECT * FROM recovery_cycle_status WHERE singleton=1").fetchone() if exists else None
            if row:
                status=row["status"]
                if status=="running":
                    owner=queue_worker_state(row["worker_pid"],row["worker_creation"])
                    status="interrupted" if owner=="gone" else "running" if owner=="live" else "owner_unknown"
                result["last_cycle"]={"cycle_id":row["cycle_id"],"started":row["started"],
                    "finished":row["finished"],"status":status,"summary":json.loads(row["summary"])}
    emit(result)
    return 0


def recovery_cycle(a):
    if not 1<=a.limit<=4 or not 1<=a.watch_timeout<=120 or not 1<=a.parallel<=2:
        raise ValueError("Recovery cycle bounds exceeded")
    queued=queue_recovery_plan(a.limit,backoff=True)
    scoped=observer_recovery_plan(a.limit)
    result={"mode":"apply" if a.apply else "preview","queued":queued,"scoped":scoped}
    if not a.apply:
        emit(result)
        return 0
    cid=cycle_begin()
    if cid is None:
        emit({**result,"cycle_status":"already_running_or_unknown"})
        return 2
    result["cycle_id"]=cid
    try:
        # Recompute after taking the cycle claim.
        result["scoped"]=scoped=observer_recovery_plan(a.limit)
        scoped_results=[]
        for item in scoped:
            if item["decision"]!="recoverable_interruption": continue
            tid=item["task_id"]
            claimed=event(tid,"monitor_interrupted",guard=lambda db,row:
                          observer_recovery_decision(db,row)=="recoverable_interruption")
            with read_connection() as db:
                row=db.execute("SELECT state,ended FROM tasks WHERE id=?",(tid,)).fetchone()
                unresolved=db.execute("SELECT 1 FROM events WHERE task_id=? AND delivery='claimed' LIMIT 1",(tid,)).fetchone()
            scoped_results.append({"task_id":tid,"claimed_interruption":bool(claimed),
                                  "state":row["state"] if row else "missing",
                                  "ended":bool(row and row["ended"]),
                                  "delivery_pending_or_unknown":bool(unresolved)})
        result["scoped_results"]=scoped_results
        queued=queue_recovery_plan(a.limit,reserve=True,backoff=True)
        result["queued"]=queued
        queued_results=apply_queue_recovery(queued,a.watch_timeout,a.parallel)
        result["queued_results"]=queued_results
        ok=queue_recovery_settled(queued_results) and all(
            r["ended"] and not r["delivery_pending_or_unknown"] for r in scoped_results)
        status="settled" if ok else "unsettled"
        cycle_finish(cid,status,result)
        result["cycle_status"]=status
        emit(result)
        return 0 if ok else 2
    except BaseException:
        cycle_finish(cid,"error",result)
        raise

def history_plan(a):
    """Report retention candidates; preserve all deduplication and recovery evidence."""
    if not 1<=a.days<=36500:
        raise ValueError("Retention days out of range")
    cutoff=(dt.datetime.now(dt.timezone.utc)-dt.timedelta(days=a.days)).isoformat()
    result={"mode":"preview","cutoff":cutoff,"eligible_tasks":0,"eligible_events":0,
            "excluded_active_tasks":0,"excluded_unsettled_tasks":0,
            "excluded_queue_tasks":0,"excluded_scoped_tasks":0,"excluded_reconciled_tasks":0,
            "excluded_cooperative_tasks":0,"native_events_retained":0}
    if DB.exists():
        with read_connection() as db:
            # Queue records remain permanent correlation evidence until an
            # independently designed tombstone/archive protocol is available.
            has_scopes=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scoped_observers'").fetchone()
            scope_filter=" AND NOT EXISTS(SELECT 1 FROM scoped_observers o WHERE o.task_id=t.id)" if has_scopes else ""
            if has_scopes:
                result["excluded_scoped_tasks"]=db.execute("SELECT COUNT(*) FROM scoped_observers").fetchone()[0]
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='monitor_reconciliations' AND type='table'").fetchone():
                scope_filter+=" AND NOT EXISTS(SELECT 1 FROM monitor_reconciliations m WHERE m.task_id=t.id)"
                result["excluded_reconciled_tasks"]=db.execute("SELECT COUNT(*) FROM monitor_reconciliations").fetchone()[0]
            scope_filter+=" AND t.mode!='acpx-owned'"
            result["excluded_cooperative_tasks"]=db.execute("SELECT COUNT(*) FROM tasks WHERE mode='acpx-owned'").fetchone()[0]
            row=db.execute("""SELECT COUNT(*) AS tasks,
                COALESCE(SUM((SELECT COUNT(*) FROM events e WHERE e.task_id=t.id)),0) AS events
                FROM tasks t WHERE t.ended IS NOT NULL AND t.ended < ?
                  AND t.mode!='acpx-queue'
                  AND EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.id)
                  AND NOT EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.id AND e.delivery NOT IN ('history-confirmed','muted'))"""+scope_filter,
                (cutoff,)).fetchone()
            result.update(eligible_tasks=row["tasks"],eligible_events=row["events"])
            result["excluded_active_tasks"]=db.execute("SELECT COUNT(*) FROM tasks WHERE ended IS NULL").fetchone()[0]
            result["excluded_unsettled_tasks"]=db.execute("""SELECT COUNT(*) FROM tasks t WHERE ended IS NOT NULL AND ended < ?
                AND mode!='acpx-queue' AND (NOT EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.id)
                OR EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.id AND e.delivery NOT IN ('history-confirmed','muted')))""",(cutoff,)).fetchone()[0]
            result["excluded_queue_tasks"]=db.execute("SELECT COUNT(*) FROM tasks WHERE mode='acpx-queue'").fetchone()[0]
            result["native_events_retained"]=db.execute("SELECT COUNT(*) FROM native_events").fetchone()[0]
    emit(result)
    return 0

class AttachOwnerUnverified(ValueError):
    """The existing monitor may still own the execution."""


def observed_child_identity(pid,creation):
    if pid is None and creation is None:
        return "not_registered"
    state=queue_worker_state(pid,creation)
    return "unknown" if state=="unowned" else state

def register_attach(a,h):
    with Handle(os.getpid()) as worker, connection() as db:
        db.execute("BEGIN IMMEDIATE")
        existing=db.execute("SELECT * FROM tasks WHERE pid=? AND creation=? AND ended IS NULL",
                            (a.pid,h.creation)).fetchone()
        if existing:
            if existing["mode"] in ("owned","acpx-owned"):
                raise AttachOwnerUnverified("An owned job cannot transfer its private job handle")
            owner_state=queue_worker_state(existing["worker_pid"],existing["worker_creation"])
            if owner_state=="unknown":
                raise AttachOwnerUnverified("Existing monitor identity cannot be verified")
            if owner_state=="live":
                if a.explicit_notify and a.notify:
                    db.execute("UPDATE tasks SET enabled=1,filters=? WHERE id=?",
                               (a.events,existing["id"]))
                return existing["id"],False
            if owner_state!="gone":
                raise AttachOwnerUnverified("No verified previous monitor identity")
            # Recover only a demonstrably departed monitor, not an inaccessible one.
            claimed=db.execute("""UPDATE tasks SET worker_pid=?,worker_creation=?,state='running',mode='attach'
                WHERE id=? AND ended IS NULL AND worker_pid=? AND worker_creation=?""",
                (os.getpid(),worker.creation,existing["id"],existing["worker_pid"],existing["worker_creation"]))
            if claimed.rowcount!=1:
                raise AttachOwnerUnverified("Monitor ownership changed before transfer")
            if a.explicit_notify and a.notify:
                db.execute("UPDATE tasks SET enabled=1,filters=? WHERE id=?",
                           (a.events,existing["id"]))
            return existing["id"],True
        tid=uuid.uuid4().hex
        db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (tid,a.agent,"attach",str(Path(a.cwd).resolve()),utc(),None,"running",
                    int(a.notify),a.events,a.pid,h.creation,os.getpid(),worker.creation,None))
        return tid,True

def attach(a):
    a.explicit_notify=a.notify is True
    a.notify=(a.agent!="fixture") if a.notify is None else a.notify
    if os.environ.get("AGENT_NOTIFY_MUTE")=="1": a.notify=False
    # Expected creation token must be obtained from independent identity inspection.
    with Handle(a.pid) as h:
        if h.creation != a.creation or not h.running():
            raise ValueError("PID identity changed or process already exited")
        if Path(h.image).name.lower() != a.image.lower():
            raise ValueError("Process image mismatch")
        tid,owner=register_attach(a,h)
        if not owner:
            emit({"task_id":tid,"event":"already_monitored"})
            return 0
        emit({"task_id":tid,"event":"attached"},sys.stderr)
        try:
            code = h.wait()
        except (KeyboardInterrupt,OSError) as exc:
            # The observer failed, not necessarily the observed process. Keep
            # the task open and retain its exact identity even when exit cannot
            # be verified. A later CLI can take over after this owner exits.
            try:
                live=h.running()
            except OSError:
                live=None
            data=run_diagnostic(tid,"attach_wait",exc)
            try:
                event(tid,"monitor_interrupted",final=False,key="monitor_interrupted:attach")
            except (OSError,ValueError,sqlite3.Error):
                # The event may have committed before delivery or its receipt failed.
                data["interruption_event_unverified"]=True
            emit({"task_id":tid,"state":"monitor_interrupted","child_pid":a.pid,
                  "child_running":live,"recoverable_identity":live is True,
                  "retry_automatically":False,**data},sys.stderr)
            return 130 if isinstance(exc,KeyboardInterrupt) else 1
        # Do not misclassify a failed delivery/receipt after a known wait result
        # as an interruption of the process observation itself.
        event(tid,classify("attach",code),code)
        emit({"task_id":tid,"exit_code":code,"state":classify("attach",code)})
        return 0

def identity(a):
    with Handle(a.pid) as h:
        emit({"pid":a.pid,"creation":h.creation,"image":Path(h.image).name,
              "running":h.running()})

def status(a):
    with connection() as db:
        rows = db.execute("SELECT * FROM tasks WHERE (? IS NULL OR id=?) AND (?=0 OR ended IS NULL) AND (?=0 OR enabled=1) ORDER BY started DESC LIMIT ?",
                          (a.id,a.id,int(a.active),int(a.monitored),max(1,min(a.limit,1000)))).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            if getattr(a,"status_schema",2)==2 and db.execute("SELECT 1 FROM sqlite_master WHERE name='monitor_reconciliations' AND type='table'").fetchone():
                reconciliation=db.execute("SELECT * FROM monitor_reconciliations WHERE task_id=?",(r["id"],)).fetchone()
                if reconciliation is not None:d["reconciliation"]=dict(reconciliation)
            diagnostic=db.execute("SELECT stage,error_type,errno,winerror FROM run_diagnostics WHERE task_id=?",(r["id"],)).fetchone()
            if diagnostic is not None: d["run_diagnostic"]=dict(diagnostic)
            if r["mode"]=="acpx-owned" and getattr(a,"status_schema",2)==2:
                turn=db.execute("SELECT * FROM cooperative_turns WHERE task_id=?",(r["id"],)).fetchone()
                if turn is not None:d["cooperative_turn"]=dict(turn)
            if r["mode"]=="acpx-queue":
                q=db.execute("SELECT record_id,request_id,session_name FROM queued_requests WHERE task_id=?",(r["id"],)).fetchone()
                if q is not None: d["queue"]=dict(q)
            if r["ended"] is None:
                owner=queue_worker_state(r["worker_pid"],r["worker_creation"])
                child=observed_child_identity(r["pid"],r["creation"])
                legacy_state=r["state"] if owner=="live" else (
                    "monitor_lost_child_running" if child=="live" else "monitor_lost_outcome_unknown")
                if getattr(a,"status_schema",2)==1:
                    # Compatibility projection only: false means not positively observed.
                    d["child_observed_running"]=child=="live"
                    d["observed_state"]=legacy_state
                else:
                    d["worker_identity_state"]=owner
                    d["child_identity_state"]=child
                    d["child_observed_running"]=None if child=="unknown" else child=="live"
                    if owner=="unknown":
                        d["observed_state"]="monitor_identity_unknown"
                    elif owner=="unowned" and r["mode"]=="acpx-queue":
                        d["observed_state"]=r["state"]
                    else:
                        d["observed_state"]=legacy_state
            d["events"] = [dict(x) for x in db.execute("SELECT kind,observed,delivery FROM events WHERE task_id=?",(r["id"],))]
            # A terminal task can still be between delivery claim and the
            # external side effect. A claimed record is never retried blindly.
            d["delivery_pending_or_unknown"]=any(e["delivery"]=="claimed" for e in d["events"])
            end = dt.datetime.fromisoformat(r["ended"] or utc())
            d["duration_seconds"] = round((end-dt.datetime.fromisoformat(r["started"])).total_seconds(),2)
            result.append(d)
    emit(result)

def doctor(a):
    with connection() as db:
        integrity=db.execute("PRAGMA quick_check").fetchone()[0]
    try:
        identity=native.toast_identity(DB) or "legacy-powershell"
        identity_valid=True
    except (OSError,ValueError):
        identity="invalid"
        identity_valid=False
    acpx=executable_status("acpx.cmd")
    node=executable_status("node.exe")
    emit({"sqlite":integrity,"python":sys.version.split()[0],
          "toast_helper":(ROOT/"bin/agent-toast.exe").is_file(),
          "toast_identity":identity,"toast_identity_config_valid":identity_valid,
          "acpx":acpx!="missing","node":node!="missing",
          "executable_sources":{"acpx":acpx,"node":node},
          "state_path":str(DB)})
    return 0 if integrity=="ok" and (ROOT/"bin/agent-toast.exe").is_file() and identity_valid else 1

def toggle(a):
    with connection() as db:
        changed=db.execute("UPDATE tasks SET enabled=? WHERE id=? AND ended IS NULL",
                           (int(a.enabled),a.id)).rowcount
    emit({"task_id":a.id,"updated":bool(changed),"enabled":a.enabled})
    return 0 if changed else 1

def agent_name(value):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}",value):
        raise argparse.ArgumentTypeError("Agent identifier must be a simple lowercase name")
    return value

def common(p):
    p.add_argument("--agent",required=True,type=agent_name)
    p.add_argument("--cwd",default=os.getcwd())
    choice=p.add_mutually_exclusive_group()
    choice.add_argument("--notify",dest="notify",action="store_true",default=None)
    choice.add_argument("--mute",dest="notify",action="store_false",help="Explicitly mute this execution")
    p.add_argument("--events",default=DEFAULT_EVENTS, type=filters)

def filters(value):
    if not set(value.split(",")).issubset(EVENTS):
        raise argparse.ArgumentTypeError("Unknown event kind")
    return value

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(required=True)
    r=sub.add_parser("run"); common(r)
    r.add_argument("--mode",choices=["native","acpx"],default="native")
    r.add_argument("--headless",action="store_true",help="Close stdin; for explicit one-shot commands only")
    r.add_argument("--resource-metrics",action="store_true",help="Optional native peak memory of the launched root process in the final receipt; headless only")
    r.add_argument("--structured",action="store_true",help="Consume official one-shot NDJSON events; do not forward raw stdout")
    r.add_argument("--forward-output",action="store_true",help="Explicitly forward raw structured stdout (may contain private content)")
    r.add_argument("--turn-hooks",action="store_true",help="Per-invocation Claude hooks; no global settings change")
    r.add_argument("--next-turn",action="store_true",help="Disarm after the next Claude terminal turn hook")
    q=sub.add_parser("queue"); common(q)
    q.add_argument("--session",required=True)
    q.add_argument("--record",required=True)
    q.add_argument("--file",required=True)
    q.add_argument("--auth-policy",choices=["fail","skip"],default="fail")
    q.add_argument("--permission-policy")
    q.add_argument("--timeout",type=int,default=None,help="Optional ACPX response deadline in seconds; omitted inherits ACPX configuration")
    q.add_argument("--submit-timeout",type=int,default=120,help="Bounded acknowledgement wait in seconds; expiry is not agent cancellation")
    q.add_argument("--watch-timeout",type=int,default=3600,help="Bounded passive observer lifetime, independent of agent execution")
    q.set_defaults(fn=queue_register)
    w=sub.add_parser("queue-watch")
    w.add_argument("id"); w.add_argument("--watch-timeout",type=int,default=3600)
    w.add_argument("--record",help="Recover only from the original ACPX acknowledgement")
    w.add_argument("--request-id",help="Exact request ID from the original acknowledgement")
    w.set_defaults(fn=queue_watch)
    recovery=sub.add_parser("queue-recover",help="Preview or recover acknowledged orphaned watchers; never resubmit")
    recovery.add_argument("--apply",action="store_true")
    recovery.add_argument("--limit",type=int,default=10)
    recovery.add_argument("--parallel",type=int,default=2)
    recovery.add_argument("--watch-timeout",type=int,default=300)
    recovery.set_defaults(fn=queue_recover)
    owner=sub.add_parser("observer-recover",help="Inspect or settle a lost scoped observer; no prompt replay")
    owner.add_argument("id")
    owner.add_argument("--apply",action="store_true")
    owner.set_defaults(fn=observer_recover)
    cycle=sub.add_parser("recovery-cycle",help="Bounded combined recovery; read-only unless --apply")
    cycle.add_argument("--apply",action="store_true")
    cycle.add_argument("--limit",type=int,default=2,help="Maximum selected tasks per recovery class (1-4)")
    cycle.add_argument("--parallel",type=int,default=2)
    cycle.add_argument("--watch-timeout",type=int,default=90)
    cycle.set_defaults(fn=recovery_cycle)
    health=sub.add_parser("recovery-health",help="Read-only last recovery cycle diagnostic")
    health.set_defaults(fn=recovery_health)
    retention=sub.add_parser("history-plan",help="Read-only retention inventory; no deletion")
    retention.add_argument("--days",type=int,default=90)
    retention.set_defaults(fn=history_plan)
    h=sub.add_parser("hook"); h.set_defaults(fn=hook)
    d=sub.add_parser("doctor"); d.set_defaults(fn=doctor)
    ns=sub.add_parser("native-status"); ns.add_argument("--limit",type=int,default=30); ns.set_defaults(fn=native.status)
    no=sub.add_parser("native-observation-plan",help="Read-only current and superseded native observation report")
    no.add_argument("--limit",type=int,default=100); no.set_defaults(fn=native.observation_plan)
    pref=sub.add_parser("preference")
    pref.add_argument("mode",choices=["mute","unmute","next-mute"])
    pref.add_argument("scope",choices=["global","agent","session"])
    pref.add_argument("key",nargs="?"); pref.set_defaults(fn=native.preference)
    r.add_argument("args",nargs=argparse.REMAINDER); r.set_defaults(fn=run)
    owned=sub.add_parser("run-owned",help="Opt-in headless native local job; descendants cleaned on exit")
    common(owned)
    owned.add_argument("args",nargs=argparse.REMAINDER); owned.set_defaults(fn=run_owned)
    cancel=sub.add_parser("cancel-owned",help="Preview cancellation of an explicitly owned job")
    cancel.add_argument("id")
    cancel.add_argument("--force",action="store_true",help="Request forced local tree termination by its live owner")
    cancel.set_defaults(fn=cancel_owned)
    co=sub.add_parser("run-cooperative",help="Restricted one-shot ACPX bridge; receipt only, explicit response timeout")
    common(co)
    co.add_argument("--file",required=True,type=Path)
    co.add_argument("--timeout",required=True,type=int,help="Explicit ACPX response timeout in seconds")
    co.set_defaults(fn=run_cooperative)
    cc=sub.add_parser("cancel-turn",help="Preview or request cancellation of an exact owned ACPX turn")
    cc.add_argument("id");cc.add_argument("--request-id",required=True)
    choice=cc.add_mutually_exclusive_group()
    choice.add_argument("--graceful",action="store_true")
    choice.add_argument("--force",action="store_true")
    cc.set_defaults(fn=cancel_turn)
    cr=sub.add_parser("interruption-plan",help="Read-only unresolved execution identity assessment; never replay")
    cr.add_argument("--limit",type=int,default=100)
    cr.set_defaults(fn=interruption_plan)
    rec=sub.add_parser("reconcile",help="Preview or explicitly reconcile a departed monitor or inconsistent native flag")
    rec.add_argument("kind",choices=("monitor","native"));rec.add_argument("id")
    rec.add_argument("--apply",action="store_true");rec.add_argument("--expect")
    rec.set_defaults(fn=reconcile)
    np=sub.add_parser("native-interruption-plan",help="Read-only native active record evidence assessment")
    np.add_argument("--limit",type=int,default=100);np.set_defaults(fn=native_interruption_plan)
    t=sub.add_parser("attach"); common(t)
    t.add_argument("--pid",type=int,required=True)
    t.add_argument("--creation",required=True); t.add_argument("--image",required=True)
    t.set_defaults(fn=attach)
    i=sub.add_parser("identify"); i.add_argument("pid",type=int); i.set_defaults(fn=identity)
    s=sub.add_parser("status"); s.add_argument("--id"); s.add_argument("--limit",type=int,default=30)
    s.add_argument("--active",action="store_true"); s.add_argument("--monitored",action="store_true")
    s.add_argument("--status-schema",type=int,choices=(1,2),default=2,
                   help="Observation schema: 2 exposes identity uncertainty; 1 retains the legacy lossy projection")
    s.set_defaults(fn=status)
    for name,enabled in [("enable",True),("disable",False)]:
        x=sub.add_parser(name); x.add_argument("id"); x.set_defaults(fn=toggle,enabled=enabled)
    a=p.parse_args()
    try:
        return a.fn(a) or 0
    except (OSError,ValueError,sqlite3.Error) as e:
        # Avoid echoing arbitrary user arguments or payloads.
        data={"error":type(e).__name__}
        if isinstance(e,InvocationError): data.update(stage="validate_arguments",reason=e.code)
        if isinstance(e,AttachOwnerUnverified): data.update(stage="attach_registration",reason="owner_identity_unknown")
        emit(data,sys.stderr)
        return 1

if __name__=="__main__":
    sys.exit(main())
