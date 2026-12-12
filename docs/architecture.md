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

## Interrupted observers and cancellation receipts

A failed attachment wait is an observation failure, not evidence that the
observed process has exited. The execution remains unsettled and keeps its
PID and creation token. The monitor records a sanitized attach_wait diagnostic
and at most one monitor_interrupted:attach event per execution. Its receipt
reports child_running as true, false or null if the handle state cannot be
queried; recoverable_identity is true only for a positively observed live
child with its recorded identity. No prompt or process is replayed. An event-recording exception is reported
as interruption_event_unverified, separately from diagnostic_persistence_failed;
it does not prove that the event failed to commit. A later
attachment can claim the same active task only after the previous owner is
proven gone. If the child has already departed and no terminal evidence is
available, the execution remains outcome-unknown; this change does not invent
an exit code or guarantee that arbitrary orphaned executions can be recovered.

Newly launched processes obtain their creation token from the original
CPython Windows Popen handle, which remains valid after rapid exit. The
wrapper borrows that handle without closing it or reopening a numeric PID.
Explicit attachment still verifies the expected image and creation token.

For a structured run classified as cancelled, a zero child exit code is
preserved in exit_code, but effective_exit_code and the wrapper exit status
are 130. Existing nonzero child codes and ACPX response-timeout precedence
remain unchanged. A failed observer is not a cancellation request; neither
this path nor attachment recovery terminates a child or its descendants.

## Opt-in owned local execution trees

`run-owned` is an explicit headless native launch, not the existing `run`
monitor. It is intended for independent one-shot commands with stdout and
stderr redirected to pipes or files. Interactive console handles are rejected
before registration. Stdin is NUL. The existing native adapter command builder
is reused; caller responsibility for agent arguments and permissions is
unchanged. This mode does not implement structured protocol observation or
scoped native-hook evidence, and retains legacy wrapped hook suppression.

The supervisor alone owns an unnamed non-inheritable Job Object with
KILL_ON_JOB_CLOSE. JOB_LIST attaches the initial process atomically at
creation; only the declared standard handles are inherited. There is no
uncontained fallback. The root creation token comes from its original process
handle. The caller deliberately opts into termination of lingering local job
members even after normal root exit, and on supervisor loss. This is not a
sandbox or a guarantee about external services, remote work or pre-existing
processes. Persistent ACPX and externally attached processes are not eligible.

`cancel-owned TASK_ID` previews eligibility without writing the registry.
`cancel-owned TASK_ID --force` transactionally records cancel_requested only
for an unsettled owned task with verified live worker and root identities.
The requester never opens a termination handle or identifies a job by name.
The live owner observes the request through the registry and acts only on its
private job handle. A request receipt is not termination confirmation; repeated
requests cannot submit work or terminate any different task. Natural root exit
may race the request. The final receipt preserves the actual root exit code
and reports whether force termination was issued. A forced local job with
root exit 130 is classified as cancelled; this is not proof of provider or
remote cancellation. Before reporting terminal success or failure, the owner
queries job accounting until zero active processes is observed. On failure,
closing the job is the fail-safe, not evidence that cleanup was verified. A
crashed supervisor may leave an unsettled record even when Windows cleaned up
the tree; no synthetic exit code or automatic replay is performed.

This is a local force-cancellation capability, not graceful shutdown or
cooperative provider cancellation. There is no new background service,
scheduler or named shared job. Older runtime versions lack these commands;
settle owned tasks before downgrading. Existing owned invocations remain pinned
to their runtime version. The database uses the existing tasks schema; mode
owned and state cancel_requested are new values for explicit consumers.


## Restricted cooperative ACPX turns (development)

The opt-in run-cooperative path is deliberately narrower than run, queue or
run-owned. It accepts a UTF-8 prompt file (at most 256 KiB), an explicit ACPX
response timeout, and the installed Copilot adapter through the qualified public
ACPX 0.23.0/0.24.0 runtime API. A source-only local fixture is also supported.
It uses a fresh temporary workspace and runtime store; --cwd is a project
label for the registry, not access to that directory. It supplies no filesystem
or terminal callbacks or MCP servers, disables adapter custom instructions
and constrains available tools. It emits control receipts only, not the agent
answer. This is not a general-purpose coding-agent execution interface or an
OS sandbox. Provider-side history and ACPX temporary state can contain prompt
data; the task registry does not store prompts or raw responses. Normal exit
removes the disposable runtime directory; a killed supervisor can leave
temporary state requiring separate review.

The original supervisor alone creates the private Job Object and control
pipes. The initial process is atomically contained, only explicit standard
handles are inherited, and the bridge never receives a named session to
cancel. Cancellation admission requires exact task and request IDs, a live
original worker and child identity, and a nonterminal registry phase.
cancel-turn previews without writes, including on legacy databases.
--graceful records a request; only the original supervisor claims and sends
it once. --force is a separate explicit request allowed after a graceful
claim. There is no automatic escalation timer. A claim is not delivery
proof; the bridge receipt is not provider completion proof. The actual
force API observation is recorded separately from its claim. A lost
supervisor is never replaced or replayed.

The additive cooperative_turns table records local admission/dispatch,
graceful and force request/claim timestamps, graceful acknowledgement, the
observed correlated wire outcome, verified control outcome, local root exit
and cleanup evidence. Terminal observation prevents new cancellation
requests but does not by itself settle the task. The supervisor drains the
bounded private control channel, validates the exact frame inventory and
request ID, and independently verifies local cleanup. Only then is a
provider outcome finalized. A cancellation before dispatch records
not_dispatched; forced local termination without terminal evidence records
unknown provider outcome. A zero exit or exit 130 alone is not provider
evidence. The terminal task event remains a separate transactional claim.
An interruption between these operations leaves recoverable metadata, not
a synthetic successful or failed provider result. The control channel and
registry are trusted local same-user boundaries, not cryptographic
authentication against a malicious local user.

The interruption-plan command reads a bounded snapshot of unresolved
tasks and native active-record counts, with exact worker/child identity
classification and any available cooperative evidence. It does not settle
records, send cancellation, reissue prompts or claim native activity from
a stale active flag. The historical database is preserved. No production
scheduler invokes this command automatically.

Older runtimes can retain the additive table and original task/event rows
but do not understand the cooperative control interface. Settle cooperative
executions before downgrading. Keep the compatible bootstrap for mixed
release inventories. Actual deployment requires a verified package and
quiescent bootstrap migration; no maintenance preconditions may be bypassed.
