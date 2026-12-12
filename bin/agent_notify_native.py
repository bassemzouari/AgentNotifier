"""Native agent event normalization and opt-out policy. No raw payload storage."""
import argparse
import ctypes as C
from ctypes import wintypes as W
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

ROOT=Path(__file__).resolve().parent.parent
STATE_DIR = Path(os.environ.get("AGENT_NOTIFIER_STATE_DIR", str(ROOT / "notification-state"))).resolve()
DB = STATE_DIR / "tasks.sqlite3"
AGENTS={"codex","claude","copilot","opencode","antigravity"}
STABLE_TURN_AGENTS={"codex","antigravity","opencode"}
TERMINAL={"turn_completed","turn_failed","turn_stopped","cancelled","execution_timeout","authentication_required"}
LABELS={"turn_completed":"Agent turn finished", "turn_failed":"Agent turn failed",
        "turn_stopped":"Agent turn stopped", "cancelled":"Agent reported cancellation",
        "execution_timeout":"Agent reported timeout", "authentication_required":"Authentication required",
        "permission_required":"Permission requested", "user_input_required":"User input requested"}
def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()
def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]
def safe_id(value):
    return isinstance(value,str) and 0<len(value)<=512 and not any(ord(c)<32 for c in value)
def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS notification_preferences(
        scope TEXT NOT NULL, key TEXT NOT NULL, mode TEXT NOT NULL,
        PRIMARY KEY(scope,key))""")
    db.execute("""CREATE TABLE IF NOT EXISTS native_sessions(
        id TEXT PRIMARY KEY, agent TEXT NOT NULL, project TEXT NOT NULL,
        sequence INTEGER NOT NULL, token TEXT, active INTEGER NOT NULL,
        started TEXT, updated TEXT NOT NULL, next_mute INTEGER NOT NULL DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS native_events(
        session TEXT NOT NULL, turn TEXT NOT NULL, kind TEXT NOT NULL,
        observed TEXT NOT NULL, delivery TEXT NOT NULL, duration REAL,
        PRIMARY KEY(session,turn,kind))""")
    db.execute("""CREATE TABLE IF NOT EXISTS scoped_observers(
        task_id TEXT PRIMARY KEY, agent TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS scoped_observer_events(
        session TEXT NOT NULL, turn TEXT NOT NULL, kind TEXT NOT NULL,
        task_id TEXT NOT NULL, PRIMARY KEY(session,turn,kind))""")
    db.execute("""CREATE TABLE IF NOT EXISTS native_superseded_observations(
        session TEXT NOT NULL, sequence INTEGER NOT NULL, agent TEXT NOT NULL,
        token TEXT, started TEXT, updated TEXT NOT NULL, superseded TEXT NOT NULL,
        successor_sequence INTEGER NOT NULL, PRIMARY KEY(session,sequence))""")
    db.execute("""CREATE TABLE IF NOT EXISTS native_late_terminals(
        session TEXT NOT NULL, sequence INTEGER NOT NULL, identity TEXT NOT NULL,
        kind TEXT NOT NULL, observed TEXT NOT NULL, PRIMARY KEY(session,sequence,kind))""")
    db.execute("""CREATE TABLE IF NOT EXISTS native_turn_ids(
        session TEXT NOT NULL, identity TEXT NOT NULL, sequence INTEGER NOT NULL,
        PRIMARY KEY(session,identity))""")
def policy_enabled(db,agent,session=None):
    schema(db)
    return not db.execute("""SELECT 1 FROM notification_preferences
       WHERE mode='mute' AND ((scope='global' AND key='*') OR
       (scope='agent' AND key=?) OR (scope='session' AND key=?)) LIMIT 1""",
       (agent,session or "")).fetchone()
@contextmanager
def connection():
    DB.parent.mkdir(parents=True, exist_ok=True)
    db=sqlite3.connect(DB,timeout=5)
    db.row_factory=sqlite3.Row
    try:
        with db:
            schema(db)
            yield db
    finally:
        db.close()
DEDICATED_ID="AgentNotifier.Desktop"

def toast_identity(database):
    """Explicit state-local opt-in; missing means legacy, invalid fails closed."""
    path=database.parent/"toast-identity.json"
    try:
        with path.open("rb") as stream:
            raw=stream.read(4097)
    except FileNotFoundError:
        return None
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result: raise ValueError("Duplicate notification identity field")
            result[key]=value
        return result
    if len(raw)>4096:
        raise ValueError("Oversized notification identity configuration")
    obj=json.loads(raw,object_pairs_hook=unique)
    if not isinstance(obj,dict) or set(obj)!={"identity"}:
        raise ValueError("Invalid notification identity configuration")
    identity=obj["identity"]
    if not isinstance(identity,str) or not (identity==DEDICATED_ID or re.fullmatch(r"AgentNotifier\.Fixture\.[a-f0-9]{32}",identity)):
        raise ValueError("Unsupported notification identity")
    return identity

def toast_command(executable,database,tag,title,body):
    identity=toast_identity(database)
    return [str(executable),*(["--identity",identity] if identity else []),tag,title,body]

def deliver(session,turn,kind,agent,project,duration):
    tag=digest(session+":"+turn+":"+kind)[:16]
    body=f"{agent} | {project[:72]} | {session[:12]}"
    if duration is not None:
        body+=f" | {duration:.1f}s"
    result="delivery-failed"
    try:
        p=subprocess.run(toast_command(ROOT/"bin/agent-toast.exe",DB,tag,
                          "AI agent: "+LABELS[kind],body),capture_output=True,
                         text=True,timeout=5,creationflags=subprocess.CREATE_NO_WINDOW)
        if p.returncode==0:
            result="history-confirmed" if "history-confirmed" in p.stdout else "submitted-not-in-history"
    except ValueError:
        result="delivery-failed"
    except (OSError,subprocess.TimeoutExpired):
        result="delivery-unknown"
    with connection() as db:
        db.execute("UPDATE native_events SET delivery=? WHERE session=? AND turn=? AND kind=?",
                   (result,session,turn,kind))
def normalize(agent,event,x):
    """Return only event identity, event class and project basename; never retain text."""
    if not isinstance(x,dict) or x.get("agent_id") or x.get("agentId"):
        return None
    sid=x.get("session_id") or x.get("sessionId") or x.get("conversationId")
    if not safe_id(sid): return None
    cwd=x.get("cwd")
    if not isinstance(cwd,str):
        paths=x.get("workspacePaths")
        cwd=paths[0] if isinstance(paths,list) and paths and isinstance(paths[0],str) else ""
    project=Path(cwd[:4096]).name[:80] if cwd else "project"
    project="".join(c for c in project if ord(c)>=32) or "project"
    turn=x.get("turn_id") or x.get("turnId")
    if agent=="antigravity":
        n=x.get("executionNum")
        turn=str(n) if type(n) is int and n>=0 else None
    if agent=="opencode":
        turn=x.get("turn_id")
    token=digest(turn) if safe_id(turn) else None
    kind=None
    if event in ("UserPromptSubmit","userPromptSubmitted","start"):
        kind="start"
        # Copilot timestamps and OpenCode message IDs provide dedup for prompt submission.
        ts=x.get("timestamp")
        if token is None and isinstance(ts,(int,str)) and len(str(ts))<=80:
            token=digest(str(ts))
    elif event in ("Stop","agentStop","complete"):
        if x.get("stop_hook_active"): return None
        if agent=="antigravity":
            if x.get("fullyIdle") is not True or token is None: return None
            reason=x.get("terminationReason")
            kind="turn_completed" if reason=="model_stop" else "turn_failed" if reason=="error" else "turn_stopped"
        else: kind="turn_completed"
    elif event=="StopFailure":
        kind="authentication_required" if x.get("error") in ("authentication_failed","cloud_credential_error","oauth_org_not_allowed") else "turn_failed"
    elif event=="Interrupt": kind="cancelled"
    elif event=="Notification":
        t=x.get("notification_type")
        kind={"permission_prompt":"permission_required","idle_prompt":"user_input_required","elicitation_dialog":"user_input_required"}.get(t) if isinstance(t,str) else None
    elif event=="PermissionRequest": kind="permission_required"
    elif event=="sessionEnd":
        r=x.get("reason")
        kind={"error":"turn_failed","abort":"cancelled","timeout":"execution_timeout"}.get(r) if isinstance(r,str) else None
    elif event in ("permission_required","user_input_required","turn_failed","cancelled"):
        kind=event
    if kind is None: return None
    return digest(agent+":"+sid),project,token,kind

def live_worker(pid, creation):
    """Positive process identity evidence only; unverifiable owners fail open."""
    if type(pid) is not int or pid <= 0 or not isinstance(creation,str) or not creation:
        return False
    try:
        k=C.WinDLL("kernel32",use_last_error=True)
        k.OpenProcess.argtypes=[W.DWORD,W.BOOL,W.DWORD]; k.OpenProcess.restype=W.HANDLE
        k.GetProcessTimes.argtypes=[W.HANDLE]+[C.POINTER(W.FILETIME)]*4
        k.GetProcessTimes.restype=W.BOOL
        k.WaitForSingleObject.argtypes=[W.HANDLE,W.DWORD]; k.WaitForSingleObject.restype=W.DWORD
        k.CloseHandle.argtypes=[W.HANDLE]; k.CloseHandle.restype=W.BOOL
        h=k.OpenProcess(0x101000,False,pid)
        if not h: return False
        try:
            times=[W.FILETIME() for _ in range(4)]
            if not k.GetProcessTimes(h,*(C.byref(t) for t in times)): return False
            actual=str((times[0].dwHighDateTime<<32)|times[0].dwLowDateTime)
            return actual==creation and k.WaitForSingleObject(h,0)==0x102
        finally:
            k.CloseHandle(h)
    except (OSError,ValueError,AttributeError):
        return False

def scoped_observer_active(db,agent,owner):
    if not isinstance(owner,str) or not re.fullmatch(r"[a-f0-9]{32}",owner):
        return False
    # Only one-shot launches explicitly registered by the wrapper qualify.
    # A queue request or persistent session is never inferred from its cwd.
    if not db.execute("SELECT 1 FROM scoped_observers WHERE task_id=? AND agent=?",(owner,agent)).fetchone():
        return False
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone():
        return False
    row=db.execute("SELECT agent,mode,ended,worker_pid,worker_creation FROM tasks WHERE id=?",(owner,)).fetchone()
    return bool(row and row["agent"]==agent and row["mode"] in ("native","acpx")
                and row["ended"] is None and live_worker(row["worker_pid"],row["worker_creation"]))

def preserve_superseded(db,row,stamp,sequence):
    """Preserve the old observation, not a claim that the old turn ended."""
    if row and row["active"]==1:
        db.execute("""INSERT INTO native_superseded_observations VALUES(?,?,?,?,?,?,?,?)""",
                   (row["id"],row["sequence"],row["agent"],row["token"],row["started"],
                    row["updated"],stamp,sequence))


def retain_late_terminal(db,sid,sequence,identity,agent,kind,stamp):
    if kind not in TERMINAL:return
    old=db.execute("""SELECT agent,token FROM native_superseded_observations
        WHERE session=? AND sequence=?""",(sid,sequence)).fetchone()
    mapping=db.execute("SELECT identity FROM native_turn_ids WHERE session=? AND sequence=?",
                       (sid,sequence)).fetchall()
    if old is not None and old["agent"]==agent and old["token"]==identity and [r[0] for r in mapping]==[identity]:
        # Only the existing unique stable identity can correlate an old turn.
        # This is not a native event claim and cannot trigger observer recovery.
        db.execute("INSERT OR IGNORE INTO native_late_terminals VALUES(?,?,?,?,?)",
                   (sid,sequence,identity,kind,stamp))


def handle(agent,event,x):
    # Explicit user environment mute remains global. Legacy wrappers without
    # a task identity retain their original behavior for upgrade compatibility.
    if os.environ.get("AGENT_NOTIFY_MUTE")=="1":
        return
    owner=os.environ.get("AGENT_NOTIFY_OWNER_TASK")
    if owner is None and os.environ.get("AGENT_NOTIFY_WRAPPED")=="1":
        return
    normalized=normalize(agent,event,x)
    if normalized is None: return
    sid,project,turn_identity,kind=normalized
    stamp=now()
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        owned=(owner is not None and os.environ.get("AGENT_NOTIFY_WRAPPED")=="1"
               and scoped_observer_active(db,agent,owner))
        row=db.execute("SELECT * FROM native_sessions WHERE id=?",(sid,)).fetchone()
        stable=agent in STABLE_TURN_AGENTS
        if stable:
            # Seed the currently retained identity when upgrading a v1 database.
            # Older identities discarded by v1 cannot be reconstructed.
            if row and row["token"] is not None:
                db.execute("INSERT OR IGNORE INTO native_turn_ids VALUES(?,?,?)",
                           (sid,row["token"],row["sequence"]))
            if turn_identity is not None:
                prior=db.execute("SELECT sequence FROM native_turn_ids WHERE session=? AND identity=?",
                                 (sid,turn_identity)).fetchone()
                if prior and (not row or prior["sequence"]!=row["sequence"]):
                    retain_late_terminal(db,sid,prior["sequence"],turn_identity,agent,kind,stamp)
                    return  # never alter the current turn or notify from an older turn
        if kind=="start":
            if row and turn_identity is not None and row["token"]==turn_identity: return
            # A duplicate start without a token during an active turn is not a new turn.
            if row and turn_identity is None and row["active"]: return
            sequence=(row["sequence"] if row else 0)+1
            preserve_superseded(db,row,stamp,sequence)
            db.execute("""INSERT INTO native_sessions(id,agent,project,sequence,token,active,started,updated)
                VALUES(?,?,?,?,?,1,?,?) ON CONFLICT(id) DO UPDATE SET
                project=excluded.project,sequence=excluded.sequence,token=excluded.token,
                active=1,started=excluded.started,updated=excluded.updated""",
                (sid,agent,project,sequence,turn_identity,stamp,stamp))
            if stable and turn_identity is not None:
                db.execute("INSERT OR IGNORE INTO native_turn_ids VALUES(?,?,?)",
                           (sid,turn_identity,sequence))
            return
        # Codex and Antigravity have stable terminal identities even without a start hook.
        if not row or (not row["active"] and turn_identity is not None and turn_identity!=row["token"] and agent in ("codex","antigravity")):
            if turn_identity is None or agent not in ("codex","antigravity"): return
            sequence=(row["sequence"] if row else 0)+1
            db.execute("""INSERT INTO native_sessions(id,agent,project,sequence,token,active,started,updated)
                 VALUES(?,?,?,?,?,1,NULL,?) ON CONFLICT(id) DO UPDATE SET
                 project=excluded.project,sequence=excluded.sequence,token=excluded.token,
                 active=1,started=NULL,updated=excluded.updated""",(sid,agent,project,sequence,turn_identity,stamp))
            row=db.execute("SELECT * FROM native_sessions WHERE id=?",(sid,)).fetchone()
        if not row["active"]: return
        if stable and turn_identity is not None:
            if row["token"] not in (None,turn_identity):
                return
            db.execute("INSERT OR IGNORE INTO native_turn_ids VALUES(?,?,?)",
                       (sid,turn_identity,row["sequence"]))
            if row["token"] is None:
                db.execute("UPDATE native_sessions SET token=? WHERE id=?",(turn_identity,sid))
        # Use sequence as the common identity; a single terminal outcome closes it.
        turn=str(row["sequence"])
        terminal=kind in TERMINAL
        enabled=not owned and policy_enabled(db,agent,sid) and not row["next_mute"]
        # Retain lifecycle evidence while the wrapper owns delivery. If the
        # owner disappears before a later hook, native observation can resume.
        delivery="suppressed-owner" if owned else ("claimed" if enabled else "muted")
        duration=None
        if row["started"]:
            duration=round(max(0,(dt.datetime.fromisoformat(stamp)-dt.datetime.fromisoformat(row["started"])).total_seconds()),2)
        inserted=db.execute("INSERT OR IGNORE INTO native_events VALUES(?,?,?,?,?,?)",
                    (sid,turn,kind,stamp,delivery,duration)).rowcount
        if not inserted: return
        if owned:
            db.execute("INSERT INTO scoped_observer_events VALUES(?,?,?,?)",(sid,turn,kind,owner))
        if terminal:
            db.execute("UPDATE native_sessions SET active=0,updated=?,next_mute=0 WHERE id=?",(stamp,sid))
        else:
            db.execute("UPDATE native_sessions SET updated=? WHERE id=?",(stamp,sid))
    if enabled: deliver(sid,turn,kind,agent,project,duration)
def preference(a):
    with connection() as db:
        if a.scope=="global": key="*"
        else: key=a.key
        if not key or len(key)>80: raise ValueError("Invalid scope key")
        if a.scope=="session" and not re.fullmatch("[a-f0-9]{32}",key): raise ValueError("Use session ID from status")
        if a.scope=="agent" and not re.fullmatch("[a-z0-9_-]{1,40}",key): raise ValueError("Invalid agent")
        if a.mode=="next-mute":
            if a.scope!="session": raise ValueError("next-mute requires session")
            changed=db.execute("UPDATE native_sessions SET next_mute=1 WHERE id=?",(key,)).rowcount
            if not changed: raise ValueError("Unknown session")
        elif a.mode=="unmute":
            db.execute("DELETE FROM notification_preferences WHERE scope=? AND key=?",(a.scope,key))
            if a.scope=="session": db.execute("UPDATE native_sessions SET next_mute=0 WHERE id=?",(key,))
        else:
            db.execute("INSERT OR REPLACE INTO notification_preferences VALUES(?,?,?)",(a.scope,key,"mute"))
    print(json.dumps({"scope":a.scope,"key":key,"mode":a.mode}))
def table_exists(db,name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone() is not None


def current_observation(db,row):
    result={"observation_state":"awaiting_terminal_observation" if row["active"] else "inactive_observation_unverified",
            "session_liveness":"not_established"}
    events=[r[0] for r in db.execute("SELECT kind FROM native_events WHERE session=? AND turn=?",
                                    (row["id"],str(row["sequence"]))) if r[0] in TERMINAL]
    provider=None
    if table_exists(db,"native_provider_reconciliations"):
        provider=db.execute("""SELECT provider,provider_version,turn_identity,terminal_status,started_at,completed_at
            FROM native_provider_reconciliations WHERE session_id=? AND sequence=?""",
            (row["id"],row["sequence"])).fetchone()
    if row["active"]:
        if events or provider is not None:
            result["observation_state"]="active_flag_conflicts_with_terminal_evidence"
        return result
    if provider is not None:
        proof=dict(provider)
        if (row["agent"]!=proof["provider"] or row["token"]!=proof["turn_identity"]
                or proof["terminal_status"] not in ("completed","failed","interrupted")
                or type(proof["completed_at"]) is not int or proof["completed_at"]<=0 or events):
            result["observation_state"]="conflicting_terminal_evidence"
        else:
            result.update(observation_state="provider_terminal_reconciled",provider_evidence=proof)
    elif len(events)==1:
        result.update(observation_state="terminal_hook_observed",terminal_kind=events[0])
    elif len(events)>1:
        result["observation_state"]="conflicting_terminal_evidence"
    return result


def superseded_observation(db,row):
    value=dict(row)
    events=[dict(r) for r in db.execute("""SELECT identity,kind,observed FROM native_late_terminals
        WHERE session=? AND sequence=? ORDER BY kind""",(row["session"],row["sequence"]))]
    if any(e["identity"]!=row["token"] or e["kind"] not in TERMINAL for e in events):
        state="conflicting_terminal_evidence"
    elif len(events)==1:state="late_terminal_observed"
    elif len(events)>1:state="conflicting_terminal_evidence"
    else:state="superseded_without_terminal"
    value.update(observation_state=state,session_liveness="not_established",late_terminal_evidence=events)
    return value


def observation_plan(a):
    """Read-only bounded observation report; no liveness or maintenance assertion."""
    if not 1<=a.limit<=1000:raise ValueError("Invalid observation limit")
    result={"current":[],"superseded":[],"provider_repairs":[],"current_count":0,"superseded_count":0,
            "provider_repair_count":0,"registry_schema":"absent","history_schema":"absent",
            "active_flag_count":0,"changed":False,"session_liveness":"not_established"}
    if DB.exists():
        db=sqlite3.connect(DB.as_uri()+"?mode=ro",uri=True,timeout=5)
        db.row_factory=sqlite3.Row
        try:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            current_tables=[table_exists(db,name) for name in ("native_sessions","native_events")]
            if any(current_tables) and not all(current_tables):
                raise ValueError("Incomplete native observation registry")
            if all(current_tables):
                result["registry_schema"]="present"
                result["current_count"]=db.execute("SELECT count(*) FROM native_sessions").fetchone()[0]
                result["active_flag_count"]=db.execute("SELECT count(*) FROM native_sessions WHERE active=1").fetchone()[0]
                for row in db.execute("""SELECT * FROM native_sessions ORDER BY active DESC,updated DESC,id LIMIT ?""",(a.limit,)):
                    result["current"].append({"session":row["id"],"sequence":row["sequence"],"agent":row["agent"],
                                              "active_flag":row["active"],**current_observation(db,row)})
            history_tables=[table_exists(db,name) for name in ("native_superseded_observations","native_late_terminals")]
            if any(history_tables) and not all(history_tables):
                raise ValueError("Incomplete superseded observation registry")
            if all(history_tables):
                result["history_schema"]="present"
                result["superseded_count"]=db.execute("SELECT count(*) FROM native_superseded_observations").fetchone()[0]
                result["superseded"]=[superseded_observation(db,row) for row in db.execute(
                    "SELECT * FROM native_superseded_observations ORDER BY superseded DESC,session,sequence LIMIT ?",(a.limit,))]
            if table_exists(db,"native_provider_reconciliations"):
                result["provider_repair_count"]=db.execute("SELECT count(*) FROM native_provider_reconciliations").fetchone()[0]
                result["provider_repairs"]=[dict(r) for r in db.execute("""SELECT session_id,sequence,provider,
                    provider_version,turn_identity,terminal_status,started_at,completed_at,reconciled
                    FROM native_provider_reconciliations ORDER BY reconciled DESC,session_id,sequence LIMIT ?""",(a.limit,))]
        finally:db.close()
    result["truncated"]=(len(result["current"])<result["current_count"] or
                         len(result["superseded"])<result["superseded_count"] or
                         len(result["provider_repairs"])<result["provider_repair_count"])
    print(json.dumps(result,ensure_ascii=True))
    return 0


def status(a):
    with connection() as db:
        rows=[dict(r) for r in db.execute("SELECT * FROM native_sessions ORDER BY updated DESC LIMIT ?",(max(1,min(500,a.limit)),))]
        for r in rows:
            r["enabled"]=policy_enabled(db,r["agent"],r["id"]) and not r["next_mute"]
            r.update(current_observation(db,r))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='native_reconciliations' AND type='table'").fetchone():
                receipt=db.execute("SELECT * FROM native_reconciliations WHERE session_id=? AND sequence=?",(r["id"],r["sequence"])).fetchone()
                if receipt is not None:r["reconciliation"]=dict(receipt)
            r["events"]=[dict(e) for e in db.execute("SELECT turn,kind,observed,delivery,duration FROM native_events WHERE session=? ORDER BY observed DESC LIMIT 20",(r["id"],))]
        prefs=[dict(r) for r in db.execute("SELECT * FROM notification_preferences")]
    print(json.dumps({"sessions":rows,"preferences":prefs},ensure_ascii=True))
def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="cmd",required=True)
    h=sub.add_parser("hook"); h.add_argument("agent",choices=sorted(AGENTS)); h.add_argument("event")
    s=sub.add_parser("status"); s.add_argument("--limit",type=int,default=30)
    c=sub.add_parser("preference"); c.add_argument("mode",choices=["mute","unmute","next-mute"]); c.add_argument("scope",choices=["global","agent","session"]); c.add_argument("key",nargs="?")
    a=p.parse_args()
    if a.cmd=="hook":
        try:
            raw=sys.stdin.buffer.read(4*1024*1024+1)
            if len(raw)<=4*1024*1024:
                handle(a.agent,a.event,json.loads(raw))
        except (OSError,ValueError,TypeError,sqlite3.Error):
            pass # Observational only; never affect permissions or prompt decisions.
        print('{"decision":"stop"}' if a.agent=="antigravity" else "{}")
        return 0
    try:
        if a.cmd=="status": status(a)
        else: preference(a)
        return 0
    except (OSError,ValueError,sqlite3.Error) as e:
        print(json.dumps({"error":type(e).__name__}),file=sys.stderr)
        return 1
if __name__=="__main__": sys.exit(main())
