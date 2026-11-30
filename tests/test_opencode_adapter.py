"""Execute the rendered OpenCode adapter with a synthetic client and recorder."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node.exe") or shutil.which("node")


@unittest.skipUnless(NODE, "Node is required for OpenCode adapter execution")
class OpenCodeAdapterTests(unittest.TestCase):
    def test_scoped_events_reach_handler_without_changing_legacy_policy(self):
        with tempfile.TemporaryDirectory(prefix="opencode-notifier-test-") as directory:
            root = Path(directory)
            recorder = root / "recorder.py"
            recorder.write_text(
                "import json, pathlib, sys\n"
                "with pathlib.Path(__file__).with_name('events.jsonl').open('a', encoding='utf-8') as out:\n"
                "    out.write(json.dumps([sys.argv[1:], json.load(sys.stdin)]) + '\\n')\n",
                encoding="utf-8",
            )
            plugin = (ROOT / "adapters/opencode.js.template").read_text(encoding="utf-8")
            plugin = plugin.replace("__PYTHON_JSON__", json.dumps(sys.executable))
            plugin = plugin.replace("__HANDLER_JSON__", json.dumps(str(recorder)))
            (root / "plugin.mjs").write_text(plugin, encoding="utf-8")
            runner = root / "runner.mjs"
            runner.write_text(
                """import {AgentNotifications} from './plugin.mjs';
const client = {session:{get:async () => ({data:{}})}};
const hooks = await AgentNotifications({directory:'fixture',client});
await hooks['chat.message']({sessionID:'session',messageID:'message'}, {});
await hooks.event({event:{type:'session.idle',properties:{sessionID:'session'}}});
""", encoding="utf-8",
            )
            events = root / "events.jsonl"
            for name, flags, expected in (
                ("direct", {}, 2),
                ("legacy", {"AGENT_NOTIFY_WRAPPED": "1"}, 0),
                ("scoped", {"AGENT_NOTIFY_WRAPPED": "1", "AGENT_NOTIFY_OWNER_TASK": "a"*32}, 2),
                ("empty-owner", {"AGENT_NOTIFY_WRAPPED": "1", "AGENT_NOTIFY_OWNER_TASK": ""}, 2),
                ("malformed-owner", {"AGENT_NOTIFY_WRAPPED": "1", "AGENT_NOTIFY_OWNER_TASK": "invalid"}, 2),
                ("muted", {"AGENT_NOTIFY_WRAPPED": "1", "AGENT_NOTIFY_OWNER_TASK": "a"*32,
                           "AGENT_NOTIFY_MUTE": "1"}, 0),
            ):
                with self.subTest(name=name):
                    if events.exists():
                        events.unlink()
                    env = {k:v for k,v in os.environ.items()
                           if not k.startswith("AGENT_NOTIFY_")}
                    env.update(flags)
                    result = subprocess.run([NODE, str(runner)], env=env,
                                            capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    records = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()] if events.exists() else []
                    self.assertEqual(len(records), expected)
                    if expected:
                        self.assertEqual([r[0] for r in records],
                                         [["hook", "opencode", "start"], ["hook", "opencode", "complete"]])
                        self.assertEqual([r[1] for r in records],
                                         [{"session_id":"session","turn_id":"message","cwd":"fixture"}]*2)


if __name__ == "__main__":
    unittest.main()
