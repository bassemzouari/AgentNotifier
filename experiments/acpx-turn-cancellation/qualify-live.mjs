// Optional live qualification of the same public per-turn API using installed Copilot.
// No prompt or raw response is saved by this script.
import assert from "node:assert/strict";
import { mkdtemp, mkdir, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { randomUUID } from "node:crypto";

const packageRoot = resolve(process.argv[2] ?? "");
const meta = JSON.parse(await readFile(join(packageRoot, "package.json"), "utf8"));
assert.equal(meta.name, "acpx");
assert.ok(["0.23.0", "0.24.0"].includes(meta.version));
const api = await import(pathToFileURL(join(packageRoot, "dist/runtime.js")).href);
const installed = api.createAgentRegistry().inspect("copilot");
assert.equal(installed?.launch?.kind, "installed", "No fallback download permitted");
const argv = installed.launch.argv;
assert.ok(argv.includes("--acp") && argv.includes("--stdio"));
const root = await mkdtemp(join(tmpdir(), "notifier-acpx-live-"));
const cwd = join(root, "workspace");
await mkdir(cwd);
const registry = api.createAgentRegistry({ overrides: { copilot: [
  ...argv, "--disable-builtin-mcps", "--no-custom-instructions", "--no-auto-update",
  "--available-tools", "ask_user", "--no-ask-user"
] } });
const evidence = { version: meta.version, adapter: "copilot", requestId: randomUUID(),
  promptObserved: false, cancellationRequested: false, cancellationWireCount: 0,
  toolEvents: 0, status: "inconclusive" };
const runtime = api.createAcpRuntime({
  cwd, agentRegistry: registry,
  sessionStore: api.createRuntimeStore({ stateDir: join(root, "state") }),
  permissionMode: "deny-all", nonInteractivePermissions: "deny",
  mcpServers: [], fs: false, terminal: false, timeoutMs: 45000,
  onAcpMessage(direction, message) {
    if (message.method === "session/cancel") evidence.cancellationWireCount++;
  }
});
try {
  const handle = await runtime.ensureSession({
    sessionKey: randomUUID(), agent: "copilot", cwd, mode: "oneshot"
  });
  const turn = runtime.startTurn({
    handle, requestId: evidence.requestId, mode: "prompt",
    text: "Text-only cancellation qualification. Write the numbers from 1 through 2000, one per line. Do not use tools, files, URLs, or external services."
  });
  assert.equal(turn.requestId, evidence.requestId);
  let cancelPromise;
  const drain = (async () => {
    for await (const event of turn.events) {
      if (event.type === "tool_call") evidence.toolEvents++;
      if (event.type === "text_delta" && event.stream !== "thought" && event.text?.length) {
        evidence.promptObserved = true;
        if (!cancelPromise) {
          evidence.cancellationRequested = true;
          // Do not block the event drain while cancellation is settling.
          cancelPromise = turn.cancel({ reason: "explicit qualification cancellation" });
          cancelPromise.catch(() => {});
        }
      }
    }
  })();
  await turn.promptStarted;
  const result = await turn.result;
  await drain;
  if (cancelPromise) await cancelPromise;
  evidence.terminalStatus = result.status;
  evidence.stopReason = result.stopReason ?? null;
  assert.equal(evidence.toolEvents, 0);
  assert.ok(evidence.promptObserved && evidence.cancellationRequested);
  assert.equal(result.status, "cancelled");
  assert.equal(result.stopReason, "cancelled");
  assert.equal(evidence.cancellationWireCount, 1);
  evidence.status = "pass";
} catch (error) {
  // Avoid copying provider or arbitrary exception content into a receipt.
  evidence.errorType = error?.name ?? "Error";
  if (typeof error?.code === "string" && /^[A-Z0-9_]{1,80}$/.test(error.code)) evidence.errorCode = error.code;
  process.exitCode = 1;
} finally {
  try {
    await runtime.shutdown();
    evidence.runtimeShutdown = "completed";
  } catch {
    evidence.runtimeShutdown = "unverified";
    evidence.status = "inconclusive";
    process.exitCode = 1;
  }
  await writeFile(join(root, "receipt.json"), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({ ...evidence, receipt: join(root, "receipt.json") }));
}
