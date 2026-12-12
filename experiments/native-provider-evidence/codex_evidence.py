"""Experimental, metadata-only Codex native turn reconciliation.

Run through AgentNotifier run-owned in an isolated maintenance registry.
Never resumes threads, starts turns, changes provider settings, or reads
message/tool items. Only the exact installed version qualified here is allowed.
"""
from __future__ import annotations
import argparse
from contextlib import closing, contextmanager
import datetime as dt
import hashlib
import json
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

VERSION = "codex-cli 0.177.3"
SOURCES = ["cli", "vscode", "exec", "appServer", "subAgent", "subAgentReview",
           "subAgentCompact", "subAgentThreadSpawn", "subAgentOther", "unknown"]
TERMINAL = {"completed", "failed", "interrupted"}
NATIVE_TERMINAL = {"turn_completed", "turn_failed", "turn_stopped", "cancelled",
                   "execution_timeout", "authentication_required"}


class EvidenceError(ValueError):
    pass


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def exact_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def unique_pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise EvidenceError("Duplicate RPC field")
        obj[key] = value
    return obj


def timestamp(value):
    return type(value) is int and 0 < value <= 253402300799


@contextmanager
def connection(path, write=False):
    mode = "rw" if write else "ro"
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        if not write:
            db.execute("PRAGMA query_only=ON")
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    finally:
        db.close()


class CodexMetadata:
    """Bounded, allowlisted stdio RPC client; no arbitrary server requests."""
    def __init__(self):
        self.launcher = shutil.which("codex.cmd")
        if not self.launcher:
            raise EvidenceError("Installed Codex CLI required")
        p = subprocess.run([self.launcher, "--version"], capture_output=True,
                           encoding="utf-8", timeout=15, check=True)
        if p.stdout.strip() != VERSION:
            raise EvidenceError("Unqualified Codex version")
        self.process = None
        self.frames = queue.Queue(maxsize=32)
        self.next_id = 0
        self.deadline = time.monotonic() + 90
        self.reader_error = False
        self.reader_thread = None

    def __enter__(self):
        self.process = subprocess.Popen([self.launcher, "app-server", "--stdio"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="strict", text=True,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.reader_thread = threading.Thread(target=self._read, daemon=True)
        self.reader_thread.start()
        try:
            self.rpc("initialize", {"clientInfo": {"name": "agentnotifier-native-evidence",
                                                    "version": "0.1.0"}})
            self.process.stdin.write('{"method":"initialized"}\n')
            self.process.stdin.flush()
            return self
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise

    def __exit__(self, kind, value, tb):
        p = self.process
        if p is None:
            return
        try:
            p.stdin.close()
            try:
                code = p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.terminate()
                p.wait(timeout=10)
                raise EvidenceError("App-server shutdown unverified")
            self.reader_thread.join(timeout=5)
            if kind is None:
                if code != 0 or self.reader_error or self.reader_thread.is_alive():
                    raise EvidenceError("App-server exit or control drain unverified")
                # The reader publishes exactly one EOF sentinel. Any other
                # pending frame is an unsolicited response or request.
                try:
                    final = self.frames.get_nowait()
                except queue.Empty as exc:
                    raise EvidenceError("Missing RPC EOF") from exc
                if final is not None or not self.frames.empty():
                    raise EvidenceError("Unexpected trailing RPC frame")
        finally:
            # Avoid closing a buffered stream from another thread while its
            # read is blocked. The containing owned job handles a lost server.
            if not self.reader_thread.is_alive():
                p.stdout.close()

    def _read(self):
        try:
            while True:
                line = self.process.stdout.readline(16 * 1024 * 1024 + 1)
                if not line:
                    break
                if len(line) > 16 * 1024 * 1024 or not line.endswith("\n"):
                    raise EvidenceError("Oversized or incomplete RPC response")
                frame = json.loads(line, object_pairs_hook=unique_pairs)
                if not isinstance(frame, dict):
                    raise EvidenceError("Invalid RPC frame")
                if "id" in frame:
                    if "method" in frame:
                        raise EvidenceError("Unexpected server request")
                    self.frames.put(frame, timeout=2)
        except (OSError, ValueError, queue.Full):
            self.reader_error = True
        finally:
            try:
                self.frames.put(None, timeout=2)
            except queue.Full:
                pass

    def rpc(self, method, params):
        if method not in ("initialize", "thread/list", "thread/turns/list"):
            raise EvidenceError("Method outside read-only allowlist")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise EvidenceError("Metadata qualification observation budget exhausted")
        self.next_id += 1
        self.process.stdin.write(json.dumps({"id": self.next_id, "method": method,
                                             "params": params}) + "\n")
        self.process.stdin.flush()
        try:
            frame = self.frames.get(timeout=min(25, remaining))
        except queue.Empty as exc:
            raise EvidenceError("RPC observation timeout") from exc
        if not isinstance(frame, dict) or type(frame.get("id")) is not int or frame["id"] != self.next_id or "method" in frame:
            raise EvidenceError("Unexpected RPC response or server request")
        if "error" in frame:
            raise EvidenceError("Read RPC rejected")
        return frame["result"]

    def pages(self, method, params, budget):
        seen = set()
        for _ in range(budget):
            response = self.rpc(method, params)
            data = response["data"]
            if not isinstance(data, list):
                raise EvidenceError("Invalid page")
            yield data
            cursor = response.get("nextCursor")
            if cursor is None:
                return
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise EvidenceError("Invalid pagination")
            seen.add(cursor)
            params = {**params, "cursor": cursor}
        raise EvidenceError("Page budget exceeded")


def registry_snapshot(db, sid):
    row = db.execute("SELECT * FROM native_sessions WHERE id=?", (sid,)).fetchone()
    if row is None:
        return None
    mapping = [dict(r) for r in db.execute("""SELECT identity,sequence FROM native_turn_ids
        WHERE session=? AND sequence=? ORDER BY identity""", (sid, row["sequence"]))]
    events = [dict(r) for r in db.execute("""SELECT * FROM native_events
        WHERE session=? AND turn=? ORDER BY kind""", (sid, str(row["sequence"])))]
    return {"row": dict(row), "mapping": mapping, "events": events}


def registry_decision(snapshot):
    if snapshot is None:
        return "missing_registry_record"
    row = snapshot["row"]
    if row["agent"] != "codex" or row["active"] != 1:
        return "not_active_codex"
    if not exact_id(row["id"]) or not exact_id(row["token"]) or type(row["sequence"]) is not int or row["sequence"] < 1:
        return "unbound_registry_identity"
    if snapshot["mapping"] != [{"identity": row["token"], "sequence": row["sequence"]}]:
        return "ambiguous_registry_mapping"
    if any(e["kind"] in NATIVE_TERMINAL for e in snapshot["events"]):
        return "existing_native_terminal"
    return "candidate"


def terminal_metadata(turn):
    # Do not accept inferred history status without a positive ending timestamp.
    if turn.get("itemsView") != "notLoaded" or turn.get("items") != []:
        raise EvidenceError("Metadata-only projection not honored")
    status = turn.get("status")
    started, completed = turn.get("startedAt"), turn.get("completedAt")
    if status not in TERMINAL or not timestamp(completed) or completed > int(time.time()) + 60:
        return None
    if started is not None and (not timestamp(started) or started > completed):
        return None
    return {"status": status, "started_at": started, "completed_at": completed}


def collect(client, targets):
    """Match only thread.id, never session-tree ID, CWD, title or time."""
    candidates = {sid: s for sid, s in targets.items() if registry_decision(s) == "candidate"}
    matched = {}
    if not candidates:
        return {}
    # Enumerate both indexed archive partitions completely for collision detection.
    for archived in (False, True):
        for rows in client.pages("thread/list", {"archived": archived, "limit": 100,
            "currentAccountOnly": True, "useStateDbOnly": True,
            "modelProviders": [], "sourceKinds": SOURCES}, 100):
            for row in rows:
                raw = row["id"]
                if not isinstance(raw, str) or not raw or len(raw) > 512:
                    raise EvidenceError("Invalid thread identity")
                sid = digest("codex:" + raw)
                if sid in candidates:
                    if sid in matched:
                        raise EvidenceError("Duplicate thread match")
                    matched[sid] = raw
    evidence = {}
    for sid, snapshot in candidates.items():
        if sid not in matched:
            evidence[sid] = ("thread_not_found", None)
            continue
        token = snapshot["row"]["token"]
        found = []
        for rows in client.pages("thread/turns/list", {"threadId": matched[sid],
            "itemsView": "notLoaded", "limit": 100}, 50):
            for row in rows:
                meta = terminal_metadata(row)
                raw = row["id"]
                if not isinstance(raw, str) or not raw or len(raw) > 512:
                    raise EvidenceError("Invalid turn identity")
                if digest(raw) == token:
                    found.append(meta)
        if len(found) != 1:
            evidence[sid] = ("ambiguous_turn" if found else "turn_not_found", None)
        elif found[0] is None:
            evidence[sid] = ("no_positive_terminal_metadata", None)
        else:
            evidence[sid] = ("exact_terminal_metadata", found[0])
    return evidence


def assess(path, sid, snapshot, found):
    result = {"session_hash": sid, "decision": registry_decision(snapshot), "changed": False}
    if result["decision"] != "candidate":
        return result
    decision, meta = found.get(sid, ("no_provider_evidence", None))
    result["decision"] = decision
    if decision != "exact_terminal_metadata":
        return result
    row = snapshot["row"]
    evidence = {"provider": "codex", "provider_version": VERSION,
                "turn_hash": row["token"], **meta}
    payload = json.dumps([str(path), snapshot, evidence], sort_keys=True,
                         ensure_ascii=True, separators=(",", ":"))
    result.update(sequence=row["sequence"], evidence=evidence,
                  review_hash=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                  session_liveness="not_inferred")
    return result


def snapshot_targets(path, selected=None):
    with connection(path) as db:
        if selected is None:
            ids = [r[0] for r in db.execute("""SELECT id FROM native_sessions
                WHERE agent='codex' AND active=1 ORDER BY id LIMIT 101""")]
            if len(ids) > 100:
                raise EvidenceError("Explicit target selection required above 100 records")
        else:
            ids = list(selected)
        return {sid: registry_snapshot(db, sid) for sid in ids}


def apply_reviewed(path, expected, found):
    if not expected or len(expected) > 100:
        raise EvidenceError("Explicit bounded reviewed batch required")
    with connection(path, write=True) as db:
        rows = [assess(path, sid, registry_snapshot(db, sid), found) for sid in expected]
        if any(row["decision"] != "exact_terminal_metadata" or row["review_hash"] != expected[row["session_hash"]]
               for row in rows):
            raise EvidenceError("Reviewed batch stale or ineligible; no writes")
        db.execute("""CREATE TABLE IF NOT EXISTS native_provider_reconciliations(
            session_id TEXT NOT NULL, sequence INTEGER NOT NULL, review_hash TEXT NOT NULL,
            reconciled TEXT NOT NULL, provider TEXT NOT NULL, provider_version TEXT NOT NULL,
            turn_identity TEXT NOT NULL, terminal_status TEXT NOT NULL, started_at INTEGER,
            completed_at INTEGER NOT NULL, PRIMARY KEY(session_id,sequence))""")
        stamp = dt.datetime.now(dt.timezone.utc).isoformat()
        for result in rows:
            sid, seq, e = result["session_hash"], result["sequence"], result["evidence"]
            db.execute("INSERT INTO native_provider_reconciliations VALUES(?,?,?,?,?,?,?,?,?,?)",
                (sid, seq, result["review_hash"], stamp, e["provider"], e["provider_version"],
                 e["turn_hash"], e["status"], e["started_at"], e["completed_at"]))
            n = db.execute("""UPDATE native_sessions SET active=0
                WHERE id=? AND agent='codex' AND sequence=? AND token=? AND active=1""",
                (sid, seq, e["turn_hash"])).rowcount
            if n != 1:
                raise EvidenceError("Native identity changed")
            result.update(changed=True, notification_sent=False)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--target", action="append", default=[],
                        help="Apply only exact reviewed SESSION_HASH=REVIEW_HASH (repeatable)")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        path = args.db.resolve(strict=True)
        if not path.is_file() or path.name != "tasks.sqlite3":
            raise EvidenceError("Existing task registry required")
        expected = {}
        for item in args.target:
            sid, sep, review = item.partition("=")
            if not sep or not exact_id(sid) or not re.fullmatch(r"[a-f0-9]{64}", review) or sid in expected:
                raise EvidenceError("Invalid or duplicate review target")
            expected[sid] = review
        if args.apply != bool(expected) or len(expected) > 100:
            raise EvidenceError("Apply requires an explicit reviewed batch")
        snapshot = snapshot_targets(path, expected if args.apply else None)
        with CodexMetadata() as client:
            found = collect(client, snapshot)
        rows = [assess(path, sid, value, found) for sid, value in snapshot.items()]
        if args.apply:
            rows = apply_reviewed(path, expected, found)
        print(json.dumps({"mode": "apply" if args.apply else "preview", "rows": rows,
                          "changed": args.apply, "provider_version": VERSION}))
        return 0
    except (EvidenceError, OSError, sqlite3.Error, ValueError, KeyError, TypeError,
            subprocess.SubprocessError) as exc:
        # Never emit raw provider exceptions, message history or command output.
        print(json.dumps({"error": str(exc) if isinstance(exc, EvidenceError) else type(exc).__name__}),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
