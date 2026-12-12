// Experimental single-turn bridge for the public ACPX runtime API.
// Internal bridge for the restricted cooperative supervisor; not a session-wide cancel interface.
import { createInterface } from "node:readline";
import { readFile, mkdir } from "node:fs/promises";
import { resolve, join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const [packageRootArg, workRootArg, adapter, timeoutArg = "45000"] = process.argv.slice(2);
const timeoutMs = Number(timeoutArg);
const emit = (frame) => process.stdout.write(JSON.stringify(frame) + "\n");
const validId = (id) => typeof id === "string" && /^[a-f0-9]{32}$/.test(id);
let requestId = null, turn = null, runtime = null, settled = false;
let started = false, cancellationRequested = false, cancellationPromise = null;
let protocolFailed = false;
let cancelError = false, toolEvents = 0;
let promptCount = 0, promptRpcId = null, terminalWireCount = 0, terminalWireReason = null;
let wireCancelCount = 0;
function observeWire(direction, message) {
  // A single owned runtime may reconnect; multiple prompt attempts are not
  // equivalent to one positively correlated terminal response.
  if (direction === "outbound" && message.method === "session/prompt") {
    promptCount++;
    promptRpcId = message.id;
  } else if (direction === "outbound" && message.method === "session/cancel") {
    wireCancelCount++;
  } else if (direction === "inbound" && promptCount === 1 &&
             promptRpcId !== undefined && promptRpcId !== null &&
             message.id === promptRpcId && !message.method && !("error" in message)) {
    terminalWireCount++;
    terminalWireReason = message.result?.stopReason ?? null;
  }
}
function wireConfirms(reason) {
  return promptCount === 1 && terminalWireCount === 1 && terminalWireReason === reason;
}
const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
function cancelCurrent() {
  if (!turn || settled || cancellationPromise) return;
  // This method is bound to the exact admitted turn. Never use runtime.cancel().
  cancellationPromise = Promise.resolve().then(() => turn.cancel({ reason: "owner requested" }));
  cancellationPromise.catch(() => { cancelError = true; });
}
let resolveStart;
const first = new Promise((resolve) => { resolveStart = resolve; });
function protocolError(reason) {
  protocolFailed = true;
  emit({ type: "protocol_error", requestId, reason });
  if (!started) resolveStart(null);
}
input.on("line", (line) => {
  if (line.length > 1024 * 1024) { protocolError("frame_too_large"); return; }
  let frame;
  try { frame = JSON.parse(line); } catch { protocolError("invalid_json"); return; }
  if (!frame || typeof frame !== "object" || Array.isArray(frame)) {
    protocolError("invalid_frame"); return;
  }
  if (!started) {
    if (frame.type !== "start" || !validId(frame.requestId) ||
        typeof frame.text !== "string" || !frame.text.trim() ||
        Buffer.byteLength(frame.text, "utf8") > 256 * 1024) {
      protocolError("invalid_start"); resolveStart(null); return;
    }
    started = true;
    requestId = frame.requestId;
    resolveStart(frame.text);
    emit({ type: "admitted", requestId });
    return;
  }
  if (frame.type !== "cancel" || !validId(frame.requestId)) {
    protocolError("invalid_control"); return;
  }
  if (frame.requestId !== requestId) {
    emit({ type: "cancel_receipt", requestId: frame.requestId, decision: "wrong_request",
      terminationConfirmed: false });
    return;
  }
  if (settled) {
    emit({ type: "cancel_receipt", requestId, decision: "settled", terminationConfirmed: false });
    return;
  }
  const decision = cancellationRequested ? "already_requested" : "requested";
  cancellationRequested = true;
  cancelCurrent();
  emit({ type: "cancel_receipt", requestId, decision, terminationConfirmed: false });
});
input.on("close", () => {
  if (!started) resolveStart(null);
  // A lost owner is not a cancellation request. The enclosing Job Object
  // is responsible for process cleanup; no new work is submitted here.
});

let result = null, shutdown = "not_started", outcome = "unknown";
let promptObserved = false;
try {
  if (!packageRootArg || !workRootArg || !["fixture", "copilot"].includes(adapter) ||
      !Number.isSafeInteger(timeoutMs) || timeoutMs < 1000 || timeoutMs > 86400000)
    throw new Error("invalid invocation");
  const packageRoot = resolve(packageRootArg), root = resolve(workRootArg);
  const metadata = JSON.parse(await readFile(join(packageRoot, "package.json"), "utf8"));
  if (metadata.name !== "acpx" || !["0.23.0", "0.24.0"].includes(metadata.version))
    throw new Error("unsupported package");
  const api = await import(pathToFileURL(join(packageRoot, "dist/runtime.js")).href);
  const text = await first;
  if (!text || protocolFailed) throw new Error("invalid admission");
  // The host creates a new disposable root; refuse reuse of its state.
  const cwd = join(root, "workspace"), stateDir = join(root, "state");
  await mkdir(cwd);
  await mkdir(stateDir);
  let argv;
  if (adapter === "fixture") {
    argv = [process.execPath, resolve(here, "../experiments/acpx-turn-cancellation/fixture.mjs")];
  } else {
    const installed = api.createAgentRegistry().inspect("copilot");
    if (installed?.launch?.kind !== "installed") throw new Error("installed adapter required");
    argv = [...installed.launch.argv, "--disable-builtin-mcps", "--no-custom-instructions",
      "--no-auto-update", "--available-tools", "ask_user", "--no-ask-user"];
  }
  if (cancellationRequested) {
    // Explicitly cancelled before submitting any ACP prompt, not provider proof.
    outcome = "cancelled_before_dispatch";
  } else {
    runtime = api.createAcpRuntime({
      cwd, agentRegistry: api.createAgentRegistry({ overrides: { [adapter]: argv } }),
      sessionStore: api.createRuntimeStore({ stateDir }),
      permissionMode: "deny-all", nonInteractivePermissions: "deny",
      mcpServers: [], fs: false, terminal: false, timeoutMs,
      onAcpMessage: observeWire
    });
    const handle = await runtime.ensureSession({
      sessionKey: requestId, agent: adapter, cwd, mode: "oneshot"
    });
    if (protocolFailed) throw new Error("invalid control before dispatch");
    if (cancellationRequested) {
      outcome = "cancelled_before_dispatch";
    } else {
      turn = runtime.startTurn({ handle, text, requestId, mode: "prompt" });
      if (turn.requestId !== requestId) throw new Error("request mismatch");
      if (cancellationRequested) cancelCurrent();
      const drain = (async () => {
        for await (const event of turn.events) {
          if (event.type === "tool_call") toolEvents++;
          if (event.type === "text_delta" && event.stream !== "thought" &&
              event.text?.length && !promptObserved) {
            promptObserved = true;
            emit({ type: "prompt_observed", requestId });
          }
          // No prompt, response, tool argument or provider error is written
          // to the control channel. This is a cancellation experiment.
        }
      })();
      // Attach rejection handlers immediately; result remains canonical.
      drain.catch(() => {});
      turn.promptStarted.then(() => emit({ type: "prompt_dispatched", requestId })).catch(() => {});
      result = await turn.result;
      settled = true;
      await drain;
      if (cancellationPromise) {
        try { await cancellationPromise; } catch { cancelError = true; }
      }
      if (result.status === "cancelled" && result.stopReason === "cancelled" && wireConfirms("cancelled"))
        outcome = "provider_cancelled";
      else if (result.status === "completed" && result.stopReason === "end_turn" && wireConfirms("end_turn"))
        outcome = "completed";
      else if (result.status === "failed") outcome = "failed";
    }
  }
} catch {
  outcome = "unknown";
} finally {
  settled = true;
  if (runtime) {
    try { await runtime.shutdown(); shutdown = "completed"; }
    catch { shutdown = "unverified"; }
  }
  if (protocolFailed || cancelError || toolEvents || shutdown === "unverified")
    outcome = "unknown";
  emit({ type: "terminal", requestId, outcome, cancellationRequested,
    providerCancellationConfirmed: outcome === "provider_cancelled",
    promptObserved, toolEvents, shutdown, promptCount, terminalWireCount,
    terminalWireReason, wireCancelCount });
  input.close();
  process.stdin.pause();
  process.exitCode = ["provider_cancelled", "cancelled_before_dispatch"].includes(outcome) ? 130 :
    outcome === "completed" ? 0 : 1;
}
