"""Opt-in, isolated OpenCode CLI acceptance with a loopback fixture provider."""
import http.server
import json
import os
import base64
import queue
import shutil
import time
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXE = os.environ.get("AGENT_NOTIFIER_OPENCODE_FIXTURE_EXE")
ACPX = os.environ.get("AGENT_NOTIFIER_ACPX_FIXTURE_ENTRY")


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        self.server.calls += 1
        if getattr(self.server,"competing",False):
            deadline=time.monotonic()+15
            while not (self.server.root/"competitor-started").exists():
                if time.monotonic()>=deadline:
                    self.server.gate_timeout=True
                    break
                time.sleep(0.05)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, reason in [({"role":"assistant","content":"FIXTURE_OK"},None),({}, "stop")]:
            chunk = {"id":"fixture","object":"chat.completion.chunk","created":1,
                     "model":"fixture","choices":[{"index":0,"delta":delta,"finish_reason":reason}]}
            self.wfile.write(("data: "+json.dumps(chunk)+"\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


@unittest.skipUnless(EXE, "Explicit isolated OpenCode binary required")
class LiveOpenCodeFixture(unittest.TestCase):
    def test_actual_plugin_lifecycle(self):
        self.run_fixture(persistent=False)

    @unittest.skipUnless(ACPX, "Explicit isolated ACPX entry required")
    def test_persistent_correlation_boundary(self):
        self.run_fixture(persistent=True)

    @unittest.skipUnless(ACPX, "Explicit isolated ACPX entry required")
    def test_competing_native_submission(self):
        self.run_fixture(persistent=True, competing=True)

    def run_fixture(self, persistent, competing=False):
        with tempfile.TemporaryDirectory(prefix="notifier-opencode-live-") as directory:
            root = Path(directory)
            env = {k:v for k,v in os.environ.items() if k.upper() in {
                "SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","PATH","SYSTEMDRIVE",
                "NUMBER_OF_PROCESSORS","PROCESSOR_ARCHITECTURE"}}
            for key, rel in {"USERPROFILE":"home","HOME":"home","APPDATA":"appdata",
                             "LOCALAPPDATA":"localappdata","XDG_CONFIG_HOME":"config",
                             "XDG_DATA_HOME":"data","XDG_CACHE_HOME":"cache",
                             "XDG_STATE_HOME":"state","TEMP":"tmp","TMP":"tmp",
                             "OPENCODE_CONFIG_DIR":"config/opencode"}.items():
                p=root/rel
                p.mkdir(parents=True,exist_ok=True)
                env[key]=str(p)
            env.update({"OPENCODE_DISABLE_AUTOUPDATE":"1","OPENCODE_DISABLE_PROJECT_CONFIG":"1",
                        "OPENCODE_DISABLE_CLAUDE_CODE":"1","OPENCODE_DISABLE_MODELS_FETCH":"1",
                        "OPENCODE_DISABLE_DEFAULT_PLUGINS":"1",
                        "NPM_CONFIG_USERCONFIG":str(root/"fixture.npmrc"),
                        "NPM_CONFIG_CACHE":str(root/"npm-cache")})
            (root/"fixture.npmrc").write_text("",encoding="utf-8")
            project = root/"project"
            project.mkdir()
            env["GIT_CONFIG_NOSYSTEM"] = "1"
            env["GIT_CONFIG_GLOBAL"] = str(root/"fixture.gitconfig")
            (root/"fixture.gitconfig").write_text("",encoding="utf-8")
            init = subprocess.run(["git","init","--quiet",str(project)],env=env,
                                  capture_output=True,text=True,timeout=15,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(init.returncode,0,init.stderr)
            def run(*args):
                return subprocess.run([EXE,*args],cwd=project,env=env,
                                      stdin=subprocess.DEVNULL,
                                      capture_output=True,text=True,encoding="utf-8",
                                      errors="replace",timeout=120 if args[0]=="run" else 20,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
            paths = run("debug","paths")
            self.assertEqual(paths.returncode,0,paths.stderr)
            self.assertTrue(paths.stdout.strip())
            self.assertTrue(all(str(root).lower() in line.lower() for line in paths.stdout.splitlines() if line.strip()),paths.stdout)
            cfg = root/"config/opencode"
            plugins = cfg/"plugins"
            plugins.mkdir()
            recorder = root/"recorder.py"
            recorder.write_text("import json,pathlib,sys\nwith pathlib.Path(__file__).with_name('events.jsonl').open('a',encoding='utf-8') as f:\n    f.write(json.dumps([sys.argv[1:],json.load(sys.stdin)])+'\\n')\n",encoding="utf-8")
            template = (ROOT/"adapters/opencode.js.template").read_text(encoding="utf-8")
            (plugins/"notifier.js").write_text(template.replace("__PYTHON_JSON__",json.dumps(sys.executable)).replace("__HANDLER_JSON__",json.dumps(str(recorder))),encoding="utf-8")
            if persistent:
                # Independent fixture-only observer: use the plugin's own SDK,
                # not a separately exposed server or a full conversation export.
                (plugins/"identity-probe.js").write_text(
                    "import {appendFileSync} from 'node:fs';\n"
                    "const target = " + json.dumps(str(root/"identities.jsonl")) + ";\n"
                    """export const IdentityProbe = async ({directory, client}) => {
  const seen = new Set();
  return {event: async ({event}) => {
    if (event.type !== 'message.part.delta') return;
    const p = event.properties;
    const sid = p.sessionID, mid = p.messageID;
    if (typeof sid !== 'string' || typeof mid !== 'string') return;
    const key = JSON.stringify([sid, mid]);
    if (seen.has(key)) return;
    seen.add(key);
    try {
      const res = await client.session.message({path:{id:sid,messageID:mid},query:{directory}});
      const info = res?.data?.info;
      if (info?.role !== 'assistant' || info.id !== mid || info.sessionID !== sid ||
          typeof info.parentID !== 'string') { seen.delete(key); return; }
      const parent = (await client.session.message({
        path:{id:sid,messageID:info.parentID},query:{directory}
      }))?.data?.info;
      if (parent?.role !== 'user' || parent.id !== info.parentID ||
          parent.sessionID !== sid) { seen.delete(key); return; }
      appendFileSync(target, JSON.stringify({session:sid,assistant:mid,parent:parent.id})+'\\n');
    } catch { seen.delete(key); }
  }};
};
""",encoding="utf-8")
            if competing:
                (plugins/"competing-probe.js").write_text(
                    "import {writeFileSync} from 'node:fs';\n"
                    "const root = " + json.dumps(str(root)) + ";\n"
                    """export const CompetingProbe = async ({directory,client}) => {
  let original;
  return {'chat.message': async (input,output) => {
    const sid=input.sessionID, mid=output?.message?.id || input.messageID;
    if (!sid || !mid) return;
    if (original === undefined) {
      original=mid;
      setTimeout(async () => {
        try {
          const r=await client.session.promptAsync({path:{id:sid},query:{directory},
            body:{model:{providerID:'fixture',modelID:'fixture'},
                  parts:[{type:'text',text:'Return FIXTURE_OK'}]}});
          if (r.error) writeFileSync(root+'/competitor-error','native submission rejected');
        } catch { writeFileSync(root+'/competitor-error','native submission failed'); }
      },300);
    } else if (mid!==original) {
      writeFileSync(root+'/competitor-started',JSON.stringify({session:sid,parent:mid,original}));
    }
  }};
};""",encoding="utf-8")
            with http.server.ThreadingHTTPServer(("127.0.0.1",0),Provider) as server:
                server.calls = 0
                server.competing=competing
                server.root=root
                server.gate_timeout=False
                worker = threading.Thread(target=server.serve_forever,daemon=True)
                worker.start()
                try:
                    config = {"autoupdate":False,"snapshot":False,"enabled_providers":["fixture"],"model":"fixture/fixture",
                              "small_model":"fixture/fixture","permission":{"*":"deny"},
                              "provider":{"fixture":{"npm":"@ai-sdk/openai-compatible","name":"Local fixture",
                                "options":{"baseURL":f"http://127.0.0.1:{server.server_port}/v1","apiKey":"fixture"},
                                "models":{"fixture":{"name":"Fixture","tool_call":False,"limit":{"context":32768,"output":1024}}}}}}
                    (cfg/"opencode.json").write_text(json.dumps(config),encoding="utf-8")
                    env.update({"AGENT_NOTIFY_WRAPPED":"1","AGENT_NOTIFY_OWNER_TASK":"a"*32})
                    if persistent:
                        self.assertEqual(run("--version").stdout.strip(),"1.19.6")
                        self.persistent_probe(root, project, env, server, competing=competing)
                        return
                    try:
                        result = run("run","--print-logs","--log-level","DEBUG","--model","fixture/fixture","--format","json","Return FIXTURE_OK")
                    except subprocess.TimeoutExpired as exc:
                        def tail(data):
                            if isinstance(data, bytes):
                                data = data.decode("utf-8", errors="replace")
                            return (data or "")[-6500:]
                        self.fail(f"Provider calls: {server.calls}; stdout: {tail(exc.stdout)}; stderr: {tail(exc.stderr)}")
                    self.assertEqual(result.returncode,0,(result.stdout+result.stderr)[-4000:])
                    self.assertGreater(server.calls,0)
                    self.assertIn("FIXTURE_OK",result.stdout)
                    events = root/"events.jsonl"
                    self.assertTrue(events.exists(),"Actual plugin did not forward events")
                    records = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()]
                    self.assertEqual([r[0] for r in records],[["hook","opencode","start"],["hook","opencode","complete"]])
                    self.assertEqual(records[0][1],records[1][1])
                    self.assertTrue(records[0][1]["session_id"])
                    self.assertTrue(records[0][1]["turn_id"])
                    print("Real OpenCode lifecycle: start/complete share exact session and turn identifiers")
                finally:
                    server.shutdown()
                    worker.join(timeout=5)

    def persistent_probe(self, root, project, env, server, competing=False):
        node = shutil.which("node.exe")
        self.assertTrue(node)
        options = dict(cwd=project, env=env, stdin=subprocess.DEVNULL,
                       text=True, encoding="utf-8", errors="replace",
                       creationflags=subprocess.CREATE_NO_WINDOW)
        version = subprocess.run([node,ACPX,"--version"],capture_output=True,
                                 timeout=10, **options)
        self.assertEqual(version.returncode,0)
        self.assertEqual(version.stdout.strip(),"0.23.0")
        home = subprocess.run([node, "-p", "require('node:os').homedir()"],
                              capture_output=True, timeout=10, **options)
        self.assertEqual(home.returncode, 0)
        self.assertEqual(Path(home.stdout.strip()), root/"home")
        config = root/"home/.acpx"
        config.mkdir()
        (config/"config.json").write_text(json.dumps({
            "agents":{"opencode":{"argv":[EXE,"acp"]}},
            "defaultPermissions":"deny-all","authPolicy":"skip"
        }), encoding="utf-8")
        mcp = root/"mcp.json"
        mcp.write_text('{"mcpServers":[]}', encoding="utf-8")
        common = [node,ACPX,"--cwd",str(project),"--auth-policy","skip",
                  "--deny-all","--no-fs","--no-terminal","--mcp-config",str(mcp),
                  "--ttl","60","--timeout","120","--format","json",
                  "--json-strict","--suppress-reads","opencode"]
        def invoke(*args):
            result = subprocess.run([*common,*args], capture_output=True,
                                    timeout=140, **options)
            self.assertEqual(result.returncode,0,
                             f"ACPX {args[0]} exit {result.returncode}: {result.stdout[-2000:]} {result.stderr[-2000:]}")
            return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        name = "notifier-fixture"
        created = False
        try:
            new = invoke("sessions","new","--name",name)
            created = True
            record = next(x["acpxRecordId"] for x in new if x.get("acpxRecordId"))
            requests = []
            for i in range(1 if competing else 2):
                prompt = root/f"prompt-{i}.txt"
                prompt.write_text("Return FIXTURE_OK",encoding="utf-8")
                result = invoke("prompt","--session",name,"--expect-record",record,
                                "--no-wait","--file",str(prompt))
                ack = next(x for x in result if x.get("action")=="prompt_queued")
                self.assertEqual(ack["acpxRecordId"],record)
                requests.append(ack["requestId"])
            self.assertEqual(len(set(requests)),1 if competing else 2)
            watch = subprocess.Popen([*common,"sessions","watch","--name",name],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **options)
            pending = queue.Queue()
            def read():
                for line in watch.stdout:
                    pending.put(line)
                pending.put(None)
            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            results = {}
            ids = {request:set() for request in requests}
            assistants = {request:set() for request in requests}
            deadline = time.monotonic()+150
            try:
                while len(results)<len(requests):
                    remaining = deadline-time.monotonic()
                    self.assertGreater(remaining,0,"Watch timeout")
                    try:
                        line = pending.get(timeout=remaining)
                    except queue.Empty:
                        self.fail("Watch timeout")
                    self.assertIsNotNone(line,"Watch ended before both results")
                    event = json.loads(line)
                    req = event.get("requestId")
                    if req not in ids:
                        continue
                    cursor = event["cursor"]
                    decoded = json.loads(base64.urlsafe_b64decode(cursor+"="*((-len(cursor))%4)))
                    self.assertEqual(decoded[0],record)
                    if event["type"]=="message":
                        message=event.get("message",{})
                        params=message.get("params",{})
                        update=params.get("update",{})
                        if message.get("method")=="session/update" and update.get("sessionUpdate")=="user_message_chunk":
                            ids[req].add((params.get("sessionId"),update.get("messageId")))
                        if message.get("method")=="session/update" and update.get("sessionUpdate")=="agent_message_chunk":
                            assistants[req].add((params.get("sessionId"),update.get("messageId")))
                    elif event["type"]=="turn_result":
                        results[req]=event["result"]["status"]
            finally:
                if watch.poll() is None:
                    watch.terminate()
                watch.wait(timeout=10)
                reader.join(timeout=10)
                watch.stdout.close()
            self.assertEqual(results,{request:"completed" for request in requests})
            self.assertGreaterEqual(server.calls,2)
            events=root/"events.jsonl"
            self.assertTrue(events.exists(),"No native hook evidence")
            records=[json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()]
            starts=[(v["session_id"],v["turn_id"]) for a,v in records if a[-1]=="start"]
            completes=[(v["session_id"],v["turn_id"]) for a,v in records if a[-1]=="complete"]
            self.assertEqual(len(starts),2)
            if competing:
                self.assertFalse(server.gate_timeout,"Competing submission did not reach hook before provider release")
                injected=json.loads((root/"competitor-started").read_text(encoding="utf-8"))
                self.assertEqual(starts,[(injected["session"],injected["original"]),
                                         (injected["session"],injected["parent"])])
            else:
                self.assertEqual(starts,completes)
            self.assertEqual(len({sid for sid,_ in starts}),1)
            self.assertEqual(len(set(starts)),2)
            # Version-pinned negative acceptance: live ACP turns do not emit
            # user_message_chunk; the upstream implementation uses it for replay.
            # If a future version exposes it, re-evaluate rather than silently
            # treating a journal interval as proof of native ownership.
            self.assertEqual(ids,{request:set() for request in requests},
                             "Native user identity evidence changed; review correlation contract")
            print(f"{len(requests)} persistent requests completed; native user IDs absent from live ACP watch")
            # Only identity triples leave the fixture plugin; no transcript export.
            sid = starts[0][0]
            required = set().union(*assistants.values())
            self.assertTrue(all(assistants.values()),"No assistant IDs in watch")
            evidence = root/"identities.jsonl"
            deadline = time.monotonic()+10
            while True:
                triples = {}
                if evidence.exists():
                    for line in evidence.read_text(encoding="utf-8").splitlines():
                        entry = json.loads(line)
                        self.assertEqual(set(entry),{"session","assistant","parent"})
                        triples.setdefault((entry["session"],entry["assistant"]),set()).add(entry["parent"])
                if required.issubset(triples):
                    break
                self.assertLess(time.monotonic(),deadline,"Scoped SDK identity lookup missing")
                time.sleep(0.1)
            parents = {}
            for request in requests:
                resolved = set()
                for key in assistants[request]:
                    self.assertEqual(key[0],sid)
                    self.assertEqual(len(triples[key]),1)
                    resolved.add((sid,next(iter(triples[key]))))
                if not competing:
                    self.assertEqual(len(resolved),1)
                parents[request] = resolved
            if competing:
                observed=parents[requests[0]]
                self.assertTrue(observed.issubset(set(starts)))
                print("Competing native submission verified; ACPX journal parent count:",len(observed))
                print("Journal includes independently submitted native parent:",starts[1] in observed)
                self.assertEqual(observed,set(starts),"Expected both native parents in one ACPX request interval")
            else:
                self.assertEqual(parents,{r:{identity} for r,identity in zip(requests,starts)})
                print("Two request-scoped assistant IDs resolve through native SDK message lookup")
        finally:
            if created:
                invoke("sessions","close",name)


if __name__ == "__main__":
    unittest.main()
