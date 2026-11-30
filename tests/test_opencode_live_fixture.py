"""Opt-in, isolated OpenCode CLI acceptance with a loopback fixture provider."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXE = os.environ.get("AGENT_NOTIFIER_OPENCODE_FIXTURE_EXE")


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        self.server.calls += 1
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
            with http.server.ThreadingHTTPServer(("127.0.0.1",0),Provider) as server:
                server.calls = 0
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


if __name__ == "__main__":
    unittest.main()
