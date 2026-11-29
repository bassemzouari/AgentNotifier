# Detached ACPX queue monitoring

Supported protocol: ACPX 0.23.0. The queue command submits to an existing named
session in the exact working directory and returns after acknowledgement,
without waiting for the agent turn. It starts a detached, bounded passive
journal watcher. It is not a general-purpose background job scheduler.

PowerShell example (from an existing authorized named ACPX session):

    $n = "$HOME\.agents\bin\agent-notify.py"
    $project = 'E:\path\to\project'
    $session = 'my-session'
    $record = acpx.cmd --cwd $project --format quiet claude sessions show $session
    python $n queue --agent claude --cwd $project --session $session --record $record --file 'E:\path\to\prompt.txt' --timeout 600 --watch-timeout 900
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
Submission has the requested timeout plus 60 seconds acknowledgement grace.
Watch timeout is independent. These timeouts are not proof that the underlying
agent has stopped. Watcher recovery replays journal evidence, not prompts.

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
