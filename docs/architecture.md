# Architecture

- bin/agent-notify.py: process monitoring, task identities, ACPX/Codex structured
  event handling, scoped Claude hooks, status and preference commands.
- bin/agent_notify_native.py: native hook normalization, per-session state,
  opt-out preferences, and delivery claims.
- adapters/: hook interface inventory and the verified OpenCode adapter template.
- platforms/windows/agent-toast.cs: WinRT delivery using the registered Windows
  PowerShell application identity. The compiled binary is generated locally.
- SQLite stores metadata, timestamps, hashed native session identifiers, and
  outcomes. It does not store prompt/response bodies.

Delivery uses a claim before the external side effect. At-most-once is not
exactly-once: a crash can leave an ambiguous claim or miss a toast. Wrapped
children inherit a marker to suppress the native observer. Existing persistent
ACPX owners may retain an older environment; universal cross-source
deduplication has not been established.

The production runtime and its database/configuration stay outside this
repository. No automatic installation or update occurs during development.

The native stable-turn history now retains hashed identities for Codex,
Antigravity and OpenCode. Delayed events referencing an already-observed
older turn cannot reopen it or terminate a newer turn. Existing databases
seed the currently retained identity on first observation; previously
discarded historical identities cannot be recovered. Events without a stable
turn identity still have the original session-sequence limitations.

Detached ACPX queue monitoring persists a submission intent before dispatch and
correlates acknowledged record/request IDs with passive journal events. The
watcher is a bounded separate process. Recovery observes the existing request;
it never resubmits. The additive queued_requests table preserves older runtime
compatibility. See detached-acpx.md for protocol scope and limitations.

## Structured execution outcomes

A child process exit code is not an inference or task-success guarantee.
For structured runs the wrapper distinguishes a correlated RPC failure,
terminal Codex ACP session-failure metadata, and the legacy untagged Codex
service-error envelope from an ordinary tagged model response. The legacy
heuristic requires the adapter's correlated initialize response and matching
session. Contradictory output evidence is unverified rather than proof of
recovery. For Codex, an end_turn without tagged final model text or positive
output-token evidence is unverified, not completed. This can include
legitimate non-inference commands; use ordinary process monitoring for those.
Unknown/malformed responses leave the request pending; incomplete prompts
and overlapping opposite-direction JSON-RPC IDs are unverified. Explicit
cancellation and other known non-normal stop reasons retain their semantics.

The final states agent_failed and agent_outcome_unknown preserve the actual
child exit code in status. The wrapper returns nonzero even when the child
returns zero; its receipt includes effective_exit_code and agent_outcome.
Existing nonzero process-failure and ACPX timeout classifications take
precedence. No raw response body is persisted. Warnings and tagged JSON-like
model output alone are not treated as provider failures. The legacy trace
cannot reliably attribute arbitrary untagged prose, identify split error
envelopes without reliable message boundaries, or prove that partial output
constitutes success. Nonstructured monitoring and detached ACPX journal
monitoring cannot recover information omitted by the upstream protocol.
Even structured completion is not validation of a deliverable.

## Process identity and attachment recovery

Attachment transfers an existing monitor's ownership only after the stored
PID and creation token are proven to identify a departed process (including
PID reuse). Access denial, incomplete identity, or a failed process query
does not establish departure. An ambiguous attach returns a nonzero result
with stage `attach_registration` and reason `owner_identity_unknown`, without
changing the existing task, notification filters, or owner. The claim runs under
an immediate SQLite transaction and additionally checks the prior owner and
nonterminal task in the update. Identity-only observations use the creation
token and handle wait state without requiring an executable-image query;
a departed process may still have a valid handle but no queryable image.
Initial explicit attachment continues to require the expected executable.

Active task status exposes `worker_identity_state` (live, gone, unknown,
unowned) and `child_identity_state` (live, gone, unknown, not_registered).
`child_observed_running` is null when observation is inconclusive, and
`observed_state` reports `monitor_identity_unknown` rather than claiming the
monitor is lost. An acknowledged detached request without a watcher retains
its recorded queue state; the unowned worker is explicit. These are point-in-time
observations, not evidence of successful execution or deliverable acceptance.
The default status schema is 2. Consumers requiring the previous boolean and
state vocabulary can explicitly request `status --status-schema 1`; this legacy
projection collapses unknown observations and must not drive ownership decisions.
