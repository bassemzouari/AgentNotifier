// Deterministic local ACP adapter. No network, tools, or persistent user state.
import { createInterface } from "node:readline";
import { randomUUID } from "node:crypto";

const sessions = new Map();
const send = (value) => process.stdout.write(JSON.stringify(value) + "\n");
const reply = (id, result) => send({ jsonrpc: "2.0", id, result });
function finish(session, reason) {
  const turn = sessions.get(session);
  if (!turn?.pending) return;
  clearTimeout(turn.pending.timer);
  const { id } = turn.pending;
  turn.pending = null;
  reply(id, { stopReason: reason });
}
const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
input.on("line", (line) => {
  const message = JSON.parse(line);
  const { id, method, params = {} } = message;
  switch (method) {
    case "initialize":
      reply(id, { protocolVersion: 1, agentCapabilities: { loadSession: true },
        agentInfo: { name: "notifier-fixture", version: "1.0.0" } });
      break;
    case "session/new": {
      const sessionId = randomUUID();
      sessions.set(sessionId, { pending: null });
      reply(id, { sessionId });
      break;
    }
    case "session/load":
      sessions.set(params.sessionId, { pending: null });
      reply(id, {});
      break;
    case "session/prompt": {
      const session = sessions.get(params.sessionId);
      if (!session || session.pending) throw new Error("unexpected prompt");
      const text = params.prompt?.filter((p) => p.type === "text").map((p) => p.text).join("");
      const duration = text === "cooperative_ignore" ? 15000 : text === "cooperative_slow" ? 8000 : text === "ignore_cancel" ? 9000 : text === "slow" ? 1400 : 80;
      session.pending = { id, ignoreCancel: ["ignore_cancel", "cooperative_ignore"].includes(text), timer: setTimeout(() => finish(params.sessionId, "end_turn"), duration) };
      send({ jsonrpc: "2.0", method: "session/update", params: {
        sessionId: params.sessionId, update: { sessionUpdate: "agent_message_chunk",
          content: { type: "text", text: "FIXTURE_STARTED" } } } });
      break;
    }
    case "session/cancel":
      if (!sessions.get(params.sessionId)?.pending?.ignoreCancel) finish(params.sessionId, "cancelled");
      if (id !== undefined) reply(id, {});
      break;
    case "session/close":
      if (sessions.get(params.sessionId)?.pending) finish(params.sessionId, "cancelled");
      sessions.delete(params.sessionId);
      if (id !== undefined) reply(id, {});
      break;
    default:
      if (id !== undefined) send({ jsonrpc: "2.0", id,
        error: { code: -32601, message: "unsupported fixture method" } });
  }
});
input.on("close", () => {
  for (const session of sessions.values()) if (session.pending) clearTimeout(session.pending.timer);
});
