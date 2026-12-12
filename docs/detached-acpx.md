# Detached ACPX queue monitoring

Recognized protocol versions: ACPX 0.23.0 and 0.24.0 (exact versions only).
Both versions passed synthetic, isolated queue submission, passive monitoring,
watcher-expiry recovery, exact request correlation and completion deduplication.
This does not establish compatibility of live sessions across an ACPX upgrade:
settle existing queued requests and close owned sessions normally before changing
an installed ACPX version. Provider-specific behavior requires separate testing.

The queue command submits to an existing named
session in the exact working directory and returns after acknowledgement,
without waiting for the agent turn. It starts a detached, bounded passive
journal watcher. It is not a general-purpose background job scheduler.

PowerShell example (from an existing authorized named ACPX session):

    $n = "$runtime\bin\agent-notify.py"   # $runtime: your installation root
    $project = 'E:\path\to\project'
    $session = 'my-session'
    $record = acpx.cmd --cwd $project --format quiet claude sessions show $session
    python $n queue --agent claude --cwd $project --session $session --record $record --file 'E:\path\to\prompt.txt' --submit-timeout 120 --watch-timeout 900
    python $n status --active

Use a fresh task-owned named session when appropriate. Use ACPX's documented
adapter authentication policy; no credentials are copied or extracted.
Default permissions are deny-all, no advertised filesystem or terminal
capabilities. Only supply a task-authorized --permission-policy file; no
permission or native hook settings are changed. --mute suppresses notification
delivery; explicit event filters and existing global/agent preferences apply.

Queue acknowledgement is not completion. The monitor stores task ID, exact
record/request identity and named session, not prompts, responses, raw journal
events or tool arguments. Only a matching record-bound terminal journal event
can settle the task. Normal completion, failure, cancellation and abnormal
stop are distinct; unrecognized outcomes remain uncertain.

An interrupted or expired watcher does not cancel the agent or replay its
prompt. Inspect status and resume the same task:

    python $n queue-watch TASK_ID --watch-timeout 900

If acknowledgement was received but SQLite persistence failed, the command
emits the original record/request receipt before attempting persistence. Only
when you have that exact receipt, and the original submitter is no longer
active, recover its correlation:

    python $n queue-watch TASK_ID --record RECORD_ID --request-id REQUEST_ID --watch-timeout 900

Never infer a request ID from another task. An unacknowledged submission has
unknown outcome; inspect ACPX and do not automatically resubmit. If both the
receipt and its persistence are lost, automatic correlation is impossible.
The queue imposes no agent response deadline by default: omit `--timeout`
to inherit ACPX configuration (a configured project/global deadline still
applies). Specify a positive `--timeout` only for an intentional execution
budget. The submission acknowledgement wait is independently bounded by
`--submit-timeout` (default 120 seconds), and the passive observer by
`--watch-timeout` (default 3600 seconds). Submission expiry is ambiguous,
not proof of cancellation; watcher expiry never cancels the agent.
Resume observation of the exact acknowledged request, never replay the prompt.
Investigate possible stalls using request identity, owner liveness, terminal
events, provider status and task-specific evidence before cancellation.

One watcher owns a task at a time using PID and process creation identity.
No always-running service or automatic reboot recovery is installed. Existing
persistent ACPX owners may retain older native-hook environments; universal
cross-source deduplication is not established. Queued cancellation before
dispatch may not produce a journal terminal event; report uncertainty rather
than guessing. Direct arbitrary ACPX --no-wait commands are not tracked by this
interface. No exactly-once external toast delivery guarantee.

Acceptance: two actual authenticated detached Claude requests in one isolated
session yielded different request IDs and one history-confirmed notification
each. The owned session was closed after verification. Automated tests cover
exact correlation, foreign journals, stop classifications, no raw content,
acknowledgement persistence failure, no automatic retry, timeout, replay and
exclusive watcher ownership. Other adapters and live pre-dispatch cancellation
remain unverified. Windows history confirmation is not visual-banner proof.

A third authenticated request verified the live recovery path: a one-second
watcher expired, reported outcome_unknown, and the same request was resumed
without resubmission. Both interruption and completion notifications were
history-confirmed; replay after completion added no events. Owned session
cleanup succeeded. All 80 regression tests passed (15 queue-specific).


## Batch recovery and retention preview

    python $n queue-recover
    python $n queue-recover --apply --limit 10 --parallel 2 --watch-timeout 300
    python $n history-plan --days 90

The first command is a read-only inventory: it identifies acknowledged tasks
whose watcher is demonstrably absent or whose process creation identity has
changed. It refuses to take over a live or unverifiable owner, and will not
guess a missing request identity. It does not create a database when none exists.
The apply command observes existing requests only, with at most four concurrent
watchers. Concurrent recovery commands still contend for the same transactional
ownership claim. Its result reports terminal task state, watcher exit code, and unsettled
delivery claims, not successful engineering work or guaranteed delivery.
A nonzero watcher exit or unsettled claim makes recovery return nonzero. No scheduler or
automatic logon/reboot task is installed.

Status exposes delivery_pending_or_unknown for a claimed toast whose delivery
result has not been persisted. This may mean an in-flight delivery or a claim
left by an interrupted process; do not resend it blindly.

The history plan is a read-only retention inventory, not deletion or archival.
Active tasks, tasks with unconfirmed or missing delivery records, all queued request correlation records
and all native event/turn identities are retained. A future retention operation
must independently preserve deduplication evidence and provide verified recovery.
Existing persistent owners can still have incompatible inherited hook state;
exact native-to-ACPX identity mapping must be verified per adapter before
cross-source suppression. No project-name or timestamp-based guessing is used.

Live development acceptance: a real authenticated Claude request was submitted
with a one-second watcher, the recovery preview found its expired observer, and
batch recovery resumed the same request without resubmission. The interruption
and completion notifications were confirmed in Windows history. The test-owned
session was closed. 90 automated tests passed (25 queue-specific).


## Scoped observer ownership

Native wrapper launches and conservatively recognized ACPX exec launches now
carry AGENT_NOTIFY_OWNER_TASK. Native hooks suppress external delivery only
when the corresponding task is registered, its agent matches, it has not
ended, and its monitor process identity is still live. They retain lifecycle
evidence as suppressed-owner. An expired or unverifiable owner does not silence
later native events. This is launch-lifetime ownership, not a security boundary
or a proof of arbitrary native-turn/request identity.

Persistent ACPX launches retain their existing suppression and mute policy
pending exact per-request attribution. They never inherit a scoped one-shot
owner identity. Explicit global AGENT_NOTIFY_MUTE is respected. Existing owners
are not restarted or modified. The legacy flag lifetime problem for persistent
owners remains unresolved; changing mute semantics would be a regression. Persistent
cross-source duplicates are possible when independent hooks fire without exact
request correlation. Do not suppress by cwd, time window, or session name.

An authenticated Claude persistent ACPX probe exposed no agentSessionId and
produced no observed native session changes. The probe-owned session was
closed. A separate authenticated direct Claude wrapper with task-local hooks
produced one Windows-history-confirmed wrapper completion and a native
suppressed-owner record. Reusing the completed owner's identity in a synthetic
later native turn restored history-confirmed native delivery. No global agent
hook configuration was changed by these probes.


Suppressed events are durably linked to their scoped task. Inspect recovery
with `observer-recover TASK_ID`; `--apply` can settle a lost monitor only when
both the recorded monitor and child identities are demonstrably gone. It emits
at most one monitor_interrupted event, subject to the task's notification
policy. The native event is evidence of a turn, not proof of process success;
no original completion toast is replayed. Live or unverifiable owners are
refused. History planning excludes scoped ownership evidence. There is no
automatic scheduler, and ambiguous delivery claims are never retried.

## Bounded recovery cycle and scheduler plan

The recovery-cycle command previews acknowledged orphaned queue tasks and
lost scoped observers. It does not write on preview. Explicit --apply acts
only on the selected existing tasks; queue recovery never resubmits prompts,
and scoped recovery checks both owner and child identities in the claim
transaction. Each class has its own limit (1-4); watcher concurrency is 1-2
and timeout is 1-120 seconds. A clean exit describes selected recovery actions,
not universal agent success or confirmation that no unresolved tasks exist.

    python $n recovery-cycle
    python $n recovery-cycle --apply --limit 2 --parallel 2 --watch-timeout 90

After deployment, generate a proposed Task Scheduler definition using the
repository script and the stable runtime root:

    python scripts/plan_recovery_task.py --root $runtime --xml

This is planning only. No task is registered. The proposed AgentNotifier-Recovery
runs as the current personal Windows user with InteractiveToken and
LeastPrivilege; at logon and every 15 minutes, it uses the matching pythonw.exe
and the stable launcher, with no console, IgnoreNew overlap handling, 10-minute
execution limit, no wake, and no new credentials. Explicit authorization and
existing-task conflict checks are required before registration. The task
must be independently accepted under its actual scheduled user environment
(including PATH, provider CLI discovery, delivery and restart behavior).
There is no automatic reboot acceptance claim. A rolled-back runtime without
recovery-cycle cannot run this action; inspect and disable the schedule before
rolling back to such a version.

A disposable managed runtime accepted the exact console-free action on an
empty database without creating it. A separate-process lost-owner fixture
produced one history-confirmed interruption notification; a repeated cycle
produced no duplicate. Windows Task Scheduler COM parsed the unregistered XML
and confirmed the resolved user identity, least privilege, interval, overlap
policy and execution limit. No persistent task was registered.

## Fair queue recovery

Recovery previews prioritize never-selected acknowledged tasks, then rotate
through previously selected tasks by durable selection ordinal (oldest
selection first). Both queue-recover --apply and recovery-cycle --apply record
the selected attempt in a writer transaction before launching a passive
watcher. A process interruption before watcher startup leaves a selected
diagnostic and advances fairness on the next run. A wall-clock change does
not affect the ordering. Existing live or unverifiable owners are excluded
and queue-watch still claims ownership independently; no prompt replay.

The preview exposes recovery_attempts, last_selected_at and
last_recovery_outcome for each unresolved queue task. A selected outcome
means only that recovery reserved an attempt, not proof of launch or delivery.
Settled/unsettled describe the existing watcher result contract; an unresolved
delivery claim is reported as delivery_unconfirmed. These are not guarantees
that a toast was visible. The latest diagnostic is retained per task, with
stale concurrent outcomes prevented from replacing a newer attempt. No raw
journal content or prompts are persisted. No cooldown, autonomous retry of
delivery claims or history deletion is added. Scoped observer recovery retains
its existing guarded behavior.

## Scheduled recovery backoff and health

The combined recovery-cycle applies a passive observation cooldown from the
last durable selection: 15 minutes, 30 minutes, 60 minutes and at most
120 minutes. A crash before dispatch still counts as a selection. The actual
scheduler cadence can make the elapsed wait longer. A large backwards clock
change is visible as deferred_clock; it is not silently bypassed. An explicit
queue-recover --apply bypasses this delay while retaining owner and request
identity checks, and records its own selection. No prompts or ambiguous
notification deliveries are retried.

    python $n recovery-cycle
    python $n recovery-health

Recovery preview is read-only. It reports deferred_cooldown or deferred_clock
and the eligible_at timestamp. The health command reads a single durable
latest-cycle record with UTC start/finish, aggregate decision/result counts,
and status. A running record with a proven dead owner is reported interrupted.
A live or unverifiable cycle owner prevents another combined apply; a proven
dead owner permits replacement. Manual queue-recover and queue-watch remain
independent, with the existing per-request ownership arbitration. This is not
a system-wide mutex for all manual watchers.

A settled cycle means selected actions settled, including an empty selection;
cooldown-deferred and otherwise unresolved tasks can still exist. Inspect
the preview as well as the health record. The record is bounded to one row;
it is not a historical log. Errors retain aggregate counts rather than raw
exception text or agent content. Old releases ignore this additive table.
The next cycle replaces the prior summary. No notification or task history
is removed. Recovery-owned and independently launched passive worker containment are described below.


## Recovery-owned Windows process containment

Each selected queue recovery action now launches its queue-watch worker
in a dedicated unnamed Windows Job Object. The job has KILL_ON_JOB_CLOSE,
does not allow breakaway, and is assigned at process creation using
STARTUPINFOEX / PROC_THREAD_ATTRIBUTE_JOB_LIST. The supervisor holds the
non-inheritable job handle; the supervisor and existing persistent ACPX
owners are not assigned to it. No post-launch PID scan, process-name kill,
or fallback to an uncontained worker is performed. Worker descendants
created normally inherit containment. Closing the job after normal exit,
timeout or supervisor termination cleans up surviving job members.

The recovery launch uses no inherited handles or visible console and keeps
the existing observer environment, bounded timeout and result checks.
Failed creation is treated as an unsettled recovery, never an agent failure.
An interrupted notification claim remains ambiguous and is not replayed.
A job-assignment incompatibility (e.g. an incompatible enclosing job) fails
closed. No job policy is changed for the enclosing process.

Scope: combined recovery-cycle and explicit queue-recover launches only.
The separate inner job for independently launched queue-watch workers is
described below. This is process lifetime containment, not a security
sandbox or a guarantee for
processes created by out-of-job brokers. Windows documentation describes
creation-time assignment and last-handle closure; no claim is made about
every possible kernel-level interruption during CreateProcessW itself.

References:
- https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects
- https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute

The real-process regression fixture verifies normal exit with a surviving
grandchild, deadline expiry, abrupt termination of the supervisor, and an
unrelated sibling remaining alive. All fixtures are synthetic; no prompt
or authenticated agent session is submitted.


## Executable resolution across launch environments

The runtime resolves exact supported CLI filenames from absolute local-drive
entries in the process PATH first, followed by configured machine and user
PATH registry values. The fallback is read-only; duplicate directories,
relative entries, implicit current-directory search and UNC paths are
excluded. REG_EXPAND_SZ values are expanded in the existing environment.
No PATH is written or globally refreshed. The first matching executable
retains precedence; ACPX queue/watch still requires its exact pinned
package version and entry point. A conflicting earlier install is not
silently skipped in favor of another package.

doctor exposes executable_sources (process_path, configured_path or
missing) for ACPX and Node without printing directory paths. Discovery is
not proof of authentication, adapter availability or supported protocol.
Children keep their existing environment; this change does not repair
arbitrary third-party subprocess PATH requirements. Stable launchers
still require a working Python interpreter. Explicit relative or network
PATH configurations are not supported by this resolver.


## Independently launched passive watchers

The original detached queue-watch process still survives submission-process
exit. It now owns a separate kill-on-close job containing its passive ACPX
watch command and descendants. Recovery-owned queue-watch processes use
the same inner job, nested within the recovery supervisor's job. Both jobs
are created and assigned at process creation, without post-launch attach.
The job handles are non-inheritable.

The passive observer's stdout is an anonymous binary pipe. Only its writer
and a NUL standard-input/error handle are explicitly inherited by the
child. The existing bounded reader and exact request correlation remain
unchanged. Raw NDJSON is not persisted. On exit or timeout the watcher
closes its job before closing the pipe, so surviving descendants cannot
hold the pipe open indefinitely within the contained tree. If job or pipe
setup fails, observation remains unresolved; no uncontained fallback or
prompt resubmission occurs.

This extends containment to new detached and manually launched queue-watch
processes, without terminating existing ACPX owners or unrelated processes.
Older already-running watchers remain pinned to their old runtime. The
same Windows job compatibility and out-of-job broker limitations apply.
Synthetic regression tests exercise stdout/EOF, nested jobs, and detached
watcher survival after submitter exit followed by abrupt watcher death.


## Persistent cross-source correlation evidence (ACPX 0.23.0)

Inspection of the installed 0.23.0 distribution confirmed that its session
serializer and reconciliation extract optional agentSessionId or sessionId
from adapter response metadata. The ACP session ID, ACPX record ID, agent
session ID and journal request ID are distinct concepts. The journal emits
turn_started and turn_result with the active requestId and record-bound
cursor; these markers do not expose an independently verified native hook
turn ID. A previous real Claude probe also lacked agentSessionId.

The configured native adapters use different identities: Claude session
and hook sequencing, Copilot session and prompt timestamp, OpenCode
session and message ID, Antigravity conversation and execution number.
A matching session alone is insufficient to prove a matching turn, and
an ACPX request ID is not a native turn ID. Exact queue-request and native
stable-turn deduplication remain enforced independently. Do not infer
cross-source identity from timestamps, cwd, session names, or the most
recent request. The next cross-source change requires an adapter-specific
verified request-to-turn identity contract; until then retain current
legacy persistent-owner behavior and avoid suppressing legitimate events.
At this historical checkpoint Codex authentication and hook trust testing
was deferred. Later workstation native one-shot acceptance is recorded in
[stable acceptance gates](stable-acceptance-gates.md); this does not
establish detached Codex queue attribution.

### OpenCode 1.19.6 correlation boundary

Source inspection at OpenCode v1.19.6 commit
f4e363c8295fa90a03dddc451882fffe8fbce357, packages/opencode/src/acp/service.ts,
shows that ordinary ACP prompts call sdk.session.prompt with the backing
session ID, model, parts, mode and directory, not params.messageId. The
response may echo params.messageId as userMessageId, which alone does not
establish that value as the native user message ID. The ACPX 0.23.0 installed
queue-owner runtime (SHA-256
4c67100029236f7ebcb5ea4fa1a3e5919afca4536b3ef3628ceddb25531e7983)
submits sessionId and prompt, without messageId. Its conversation reducer
assigns a separate local message identity. Neither equality by session alone
nor equality of an echoed client ID proves a native turn match.

The isolated OpenCode CLI test in PR #32 establishes real native start/complete
identity consistency only. It is not an ACPX persistent-session test. Keep
legacy persistent suppression unchanged until a supported adapter contract
binds record, request, native session and native turn. Any proposed extension
must reject missing, foreign, ambiguous and replayed identities; exercise two
or more requests in one session, competing native events, interruption and
recovery; preserve existing notification and mute semantics; and retain only
necessary correlation metadata. Do not patch installed upstream packages or
infer identities from message content, time, cwd or ordering.

A further supported observation path exists: OpenCode v1.19.6
`packages/opencode/src/acp/event.ts` emits `user_message_chunk` session
updates containing the backing user message ID. ACPX 0.23.0 journal readers
attach the currently active request ID and record-bound cursor to protocol
messages. The JSON watch renderer retains these updates (read suppression
only sanitizes read/tool payloads). This is a candidate correlation signal,
not proof of exclusive request attribution: journal request labels reflect
writer lifecycle, and replay, delayed messages, or another client may expose
an older or unrelated user message within a request interval. Validate actual
watch output against native hook identities for distinct requests in an
isolated session. Require an independent exclusivity/identity guarantee
before enabling cross-source delivery suppression. No new correlation data
is collected or persisted by this documentation change.

### Live negative acceptance (OpenCode 1.19.6 / ACPX 0.23.0)

Two isolated persistent requests with identical prompt text completed, with
distinct ACPX request IDs and matching start/complete native hook pairs in
one native session. Record-bound watch cursors were verified. Neither request
exposed a live `user_message_chunk` identity. Upstream event.ts confirms that
this emission is on the replay path; live text deltas are assistant-only.
The opt-in version-pinned compatibility test preserves this negative result.
To reproduce, set AGENT_NOTIFIER_OPENCODE_FIXTURE_EXE and
AGENT_NOTIFIER_ACPX_FIXTURE_ENTRY to the installed trusted executable and
ACPX dist/cli.js respectively, then run
`python -m unittest discover -s tests -p test_opencode_live_fixture.py -k persistent -v`.
No production handler is invoked; a temporary recorder substitutes for it.
The test uses an isolated ACPX home and closes its named fixture session.

An alternative investigation is to join a live ACP assistant message ID to
its native assistant record's parentID via a supported, appropriately scoped
native interface. This is not yet an attribution contract: access to the
correct native instance, message role, parent session, exclusivity and replay
behavior must all be verified. Until then no cross-source suppression changes.

### Positive parent-identity acceptance

The same isolated persistent fixture also passed exact parent resolution for
both requests (65.595 seconds, OpenCode 1.19.6 / ACPX 0.23.0). Request-scoped
`agent_message_chunk` identities were resolved against the fixture-only native
CLI export. Assistant and parent roles, native session IDs, distinct parent
IDs and independently recorded start/complete hook identities all matched.
The watcher stream was explicitly closed; no ResourceWarning was reported.
This establishes the sequential isolated mapping, not exclusive ownership
under external concurrency, replay or recovery. The export reads synthetic
transcripts in memory and is not an approved production monitoring mechanism.
Production requires a supported scoped message lookup, validation of the
native instance and a durable request-ownership contract. No suppression
behavior changes are included.

### Scoped native lookup acceptance

The persistent fixture subsequently passed in 63.576 seconds with the
full-session export removed. An independent test-only OpenCode plugin
used its supplied client.session.message API to retrieve the individual
assistant and parent records and validate their IDs, roles and session.
Only session/assistant/parent identity triples left that observer; the SDK
responses themselves can contain message content in memory. Both ACPX
requests resolved to their independently captured native hook identities.
The production adapter is unchanged. This verifies the scoped lookup
mechanism, not exclusive request ownership, adversarial concurrency,
replay handling or durable suppression. Those remain separate gates.

### Competing native submission: demonstrated ownership ambiguity

The isolated OpenCode 1.19.6 / ACPX 0.23.0 competing fixture passed in
66.393 seconds. A test-only plugin submitted a second native prompt through
its SDK into the same session, while the loopback provider withheld its
response until the distinct native submission was recorded. One ACPX queue
request completed; its journal contained assistant identities resolving to
both native user-message parents, including the independently submitted one.
This is a concrete counterexample to treating request-scoped assistant
identity or native parent lookup alone as proof of request ownership. Even a
single observed parent may be foreign if other updates are absent. Do not
implement singleton matching or suppress by journal interval. Require an
explicit admission-to-native-turn binding or independently verified exclusive
session ownership; retain existing delivery behavior until then.
The competing fixture is opt-in and uses the same isolated synthetic provider
and recorder as the sequential test; no production adapter is changed.
Reproduce with the same fixture environment and `-k competing` instead of
`-k persistent`. The stricter final assertion requires both native parents.
