# Exact-turn cooperative cancellation experiment

## Scope

This directory qualifies the installed public ACPX runtime API without changing
the AgentNotifier portable package, stable launchers, provider configuration,
existing sessions, schedulers or production defaults. It is not a supported
production CLI. The scripts use synthetic prompts, a disposable workspace and
runtime state, and an isolated AgentNotifier database. The live Copilot test
can create ordinary provider-side session history; neither the control-channel
receipt nor the AgentNotifier test registry contains the prompt or raw response.

## Why not the named-session cancel CLI?

In ACPX 0.23.0, the public CLI resolves a named session and then cancels its
current prompt. It does not expose a caller-supplied request ID precondition.
Checking a record ID or observing a current turn immediately before that call
does not make the check and cancellation atomic. This is a scope limitation,
not a demonstrated upstream defect. Do not patch the installed package or
call its private IPC modules. The exported runtime API provides
`runtime.startTurn(input)`, `turn.cancel()` and `turn.result`. We keep the
original turn object in the same process, rather than reconstruct a cancellation
target from names, timestamps or the latest active request.

## Experiments

- `fixture.mjs`: deterministic local ACP adapter; supports normal completion,
  cooperative cancellation and a turn that deliberately ignores cancel.
- `qualify.mjs`: four turn-scope cases, including queued and stale turns.
- `qualify-live.mjs`: optional text-only live Copilot runtime probe.
- `bin/agent_notify_acpx.mjs`: experimental one-admission bridge with exact request identity,
  private stdin control and sanitized NDJSON receipts. Uses only supported
  exported runtime methods. A successful cancel receipt acknowledges a request,
  not completion. An actual provider cancellation requires both the canonical
  turn result and one matching inbound JSON-RPC prompt response with
  `stopReason: "cancelled"`. No process is killed by this bridge.
- `qualify-bridge.py`: test-only host and supervisor. Launches the host through
  the existing `run-owned` Job Object; the host creates a private pipe to the
  bridge. It tests a wrong request ID, duplicate cancellation, cancellation
  before dispatch, normal completion, ignored cancellation without escalation,
  and an explicitly authorized fixture-only force escalation.

Run from the repository root with installed Node, Python and a previously
qualified AgentNotifier runtime. Do not install dependencies or auto-download
adapters as part of these scripts.

    $acpx = Join-Path (Split-Path (Get-Command acpx.cmd).Source) 'node_modules/acpx'
    node.exe experiments/acpx-turn-cancellation/qualify.mjs $acpx
    python -B experiments/acpx-turn-cancellation/qualify-bridge.py qualify --package $acpx --root <new-disposable-directory> --launcher <existing-agent-notify.py>

For a restricted text-only authenticated Copilot probe add
`--adapter copilot` to the last command, or run `qualify-live.mjs` with the
same package root. The live probe refuses an uninstalled adapter. It does not
grant filesystem or terminal callbacks, advertise MCP servers or enable tools.

Use only exact versions 0.23.0 and 0.24.0 in this qualification. Package root
and launcher are trusted local inputs, not an untrusted plugin-loading surface.
The private control pipe is not a multi-user authentication boundary. Bounds on
experimental fixture waits are observation/test budgets, not a production
default execution deadline.

## Outcome contract and escalation

| Evidence | Meaning |
| --- | --- |
| Cancel receipt requested | Exact turn cancellation requested, not settled |
| Wrong request ID | No cancellation invoked |
| Already requested | No duplicate cancellation invocation |
| Cancelled before dispatch | No prompt sent by the bridge |
| Canonical cancelled result and matching wire terminal | Provider/adapter confirmed cancellation |
| Natural end_turn after request | Actual completion wins; no cancellation claim |
| Force request accepted | Request to existing job owner; not termination proof |
| Job drained after forced termination | Local owned tree gone; provider outcome may be unknown |
| Missing/malformed/conflicting evidence | Unknown; do not replay automatically |

The experimental one-second grace period is used only for the synthetic
noncooperating fixture and requires explicit force selection in the harness.
There is no automatic production escalation. A force-only Job Object does
not constitute a remote-service cancellation or sandbox guarantee.

## Integration gates

The existing `run-owned` classifier is intentionally process-oriented:
a gracefully cancelled bridge exits 130 without local force, which is currently
recorded as process_failed. Do not relabel arbitrary native exit 130 as provider
cancellation. A production integration must use an authenticated private
supervisor-to-bridge channel, persist the exact request identity and separate
provider terminal status from local process and cleanup evidence. Its registry
request state machine must distinguish graceful requests, force authorization,
expiry, completion races and lost ownership. Use bounded control/observation
waits without imposing a default execution deadline. Retain the old modes.

The extended runtime format now provides an explicit four-file inventory and
journaled bootstrap migration. See [runtime management](../../docs/versioned-runtime.md).
The single shared bridge module lives in bin/agent_notify_acpx.mjs; the source
checkout's fixture adapter is not part of the portable package. The experiment
host and tests are not distributed. The restricted development supervisor now integrates the additive durable registry
through private control pipes. See the architecture and versioned-runtime
pages. General tool-using agents, production maintenance and release gates
remain separate requirements.
