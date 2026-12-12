// Qualification of ACPX's public per-turn cancellation API.
// Deliberately not an installed AgentNotifier command.
import assert from "node:assert/strict";
import { mkdtemp, mkdir, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { randomUUID } from "node:crypto";

const here = dirname(fileURLToPath(import.meta.url));
const packageRoot = resolve(process.argv[2] ?? "");
const metadata = JSON.parse(await readFile(join(packageRoot, "package.json"), "utf8"));
assert.equal(metadata.name, "acpx");
assert.ok(["0.23.0", "0.24.0"].includes(metadata.version), "unqualified ACPX version");
const api = await import(pathToFileURL(join(packageRoot, "dist/runtime.js")).href);
const root = await mkdtemp(join(tmpdir(), "notifier-acpx-turn-"));
const cwd = join(root, "workspace");
await mkdir(cwd);
const registry = api.createAgentRegistry({ overrides: {
  fixture: [process.execPath, join(here, "fixture.mjs")]
} });
const trace = [];
const runtime = api.createAcpRuntime({
  cwd, agentRegistry: registry,
  sessionStore: api.createRuntimeStore({ stateDir: join(root, "state") }),
  permissionMode: "deny-all", nonInteractivePermissions: "deny",
  mcpServers: [], fs: false, terminal: false, timeoutMs: 12000,
  onAcpMessage(direction, message) {
    if (["session/prompt", "session/cancel"].includes(message.method)) {
      trace.push({ direction, method: message.method, sessionId: message.params?.sessionId });
    }
  }
});
const cases = [];
async function newSession() {
  return await runtime.ensureSession({ sessionKey: randomUUID(), agent: "fixture",
    cwd, mode: "persistent" });
}
function turn(handle, text) {
  const requestId = randomUUID();
  const active = runtime.startTurn({ handle, text, requestId, mode: "prompt" });
  assert.equal(active.requestId, requestId);
  // Drain only known fixture event types; never use text as completion evidence.
  const events = (async () => {
    for await (const event of active.events) {
      assert.notEqual(event.type, "tool_call");
    }
  })();
  const result = async () => {
    const value = await active.result;
    await events;
    return value;
  };
  return { active, result, requestId };
}
function countCancel() { return trace.filter(x => x.method === "session/cancel").length; }
async function check(name, run) {
  await run();
  cases.push({ name, status: "pass" });
  console.log(JSON.stringify(cases.at(-1)));
}
try {
  const h = await newSession();
  let finished;
  await check("active_turn_cancel", async () => {
    finished = turn(h, "slow");
    await finished.active.promptStarted;
    const before = countCancel();
    await finished.active.cancel({ reason: "fixture requested" });
    const result = await finished.result();
    assert.equal(result.status, "cancelled");
    assert.equal(result.stopReason, "cancelled");
    assert.equal(countCancel(), before + 1);
  });
  await check("stale_turn_cannot_cancel_next_turn", async () => {
    const next = turn(h, "slow");
    await next.active.promptStarted;
    const before = countCancel();
    await finished.active.cancel({ reason: "stale fixture request" });
    const result = await next.result();
    assert.equal(result.status, "completed");
    assert.equal(result.stopReason, "end_turn");
    assert.equal(countCancel(), before);
  });
  await check("one_turn_cancel_does_not_stop_other_session", async () => {
    const other = await newSession();
    const a = turn(h, "slow"), b = turn(other, "slow");
    await Promise.all([a.active.promptStarted, b.active.promptStarted]);
    const before = countCancel();
    await a.active.cancel({ reason: "fixture request A" });
    const [ra, rb] = await Promise.all([a.result(), b.result()]);
    assert.equal(ra.status, "cancelled");
    assert.equal(rb.status, "completed");
    assert.equal(countCancel(), before + 1);
  });
  await check("cancel_queued_turn_does_not_cancel_running_turn", async () => {
    const a = turn(h, "slow");
    await a.active.promptStarted;
    const b = turn(h, "slow");
    const before = countCancel();
    await b.active.cancel({ reason: "cancel before admission" });
    const [ra, rb] = await Promise.all([a.result(), b.result()]);
    assert.equal(ra.status, "completed");
    assert.equal(rb.status, "cancelled");
    assert.equal(countCancel(), before);
  });
} finally {
  await runtime.shutdown();
  const receipt = { version: metadata.version, cases, trace, isolatedState: root };
  await writeFile(join(root, "receipt.json"), JSON.stringify(receipt, null, 2));
  console.log(JSON.stringify({ version: metadata.version, cases, receipt: join(root, "receipt.json") }));
}
