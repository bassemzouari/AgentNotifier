# Codex exact-turn native evidence experiment

This source-only maintenance utility is not in the distributed AgentNotifier
inventory. It qualifies the installed Codex CLI 0.177.3 public app-server
protocol against historical native records without starting or resuming agent
turns. Do not treat it as a general provider-history importer.

## Evidence contract

Codex UserPromptSubmit identifies a ThreadId and a turn ID. Match only
SHA-256("codex:" + thread.id)[:32] and SHA-256(turn.id)[:32], together with
the registry's unique current sequence mapping. Never match a shared
session-tree ID, project, time, title or latest turn heuristically.

The client uses only initialize/initialized, thread/list and thread/turns/list.
Thread discovery uses current-account indexed history (both archive partitions)
and bounds pagination. The turn request uses itemsView=notLoaded and refuses
any response containing turn items. Thread list includes preview/title fields
in its normal schema; the utility discards them and emits no raw provider
response, prompt, message, command or raw thread ID. No credential/config
file is read by this utility. Starting the installed app-server may perform
its ordinary startup operations; this is not a guarantee of zero writes to
provider-owned caches.

A repair requires one exact terminal status (completed, failed, interrupted)
and a positive completion timestamp; a missing timestamp, unfinished turn,
missing index record, duplicate identity, conflicting local terminal evidence,
unsupported version, failed RPC, incomplete pagination or invalid frame never
establishes eligibility. The timestamp is consistency evidence, not identity.
The result describes the recorded historical turn, not current process or
external session liveness. No account switch, raw transcript fallback or
automatic replay is attempted.

## Usage (Windows)

Run in a disposable/explicitly reviewed database using the qualified existing
run-owned fixture wrapper and a separate maintenance registry. The wrapper's
Job Object contains the subprocess tree. Use the actual path to the script
and an existing tasks.sqlite3 file.

    $env:AGENT_NOTIFIER_STATE_DIR = $isolatedMaintenanceState
    $env:AGENT_NOTIFY_MUTE = '1'
    python $notifier run-owned --agent fixture --mute --cwd $worktree -- -B $script --db $database
    python $notifier run-owned --agent fixture --mute --cwd $worktree -- -B $script --db $database --apply --target SESSION_HASH=REVIEW_HASH

Each target is explicit, up to 100. Apply re-queries the provider, re-evaluates
all reviewed snapshots inside BEGIN IMMEDIATE and either commits the whole
reviewed batch or refuses. No imported JSON file can provide authority for
an apply. The snapshot hash binds the database path, entire registry row,
current mapping/events and sanitized provider metadata. It is a stale-review
precondition, not a cryptographic signature or cross-user security boundary.
Historical provider data is evidence observed during that read; there is no
cross-system transaction or claim about future provider history edits.

An apply changes only the exact current active flag, preserving next-mute,
sequence, token, timestamps, all existing native events and turn mappings.
It appends a native_provider_reconciliations audit receipt. There is no
synthetic terminal hook event, notification resend, task mutation, cancellation
or termination of actual provider sessions. The app-server helper is a fresh
local stdio process, not the existing daemon.

Before live use, take a protected consistent SQLite backup, verify exact
source and the applicable version, run a fresh preview and inspect the
candidate scope. This is separate from bootstrap migration. Never treat
historical turn repair as proof of maintenance-window quiescence. Claude and
Copilot unbound records remain outside this adapter.

## Qualification

    python -B -m unittest discover -s experiments/native-provider-evidence -v

Synthetic tests cover positive correlation, invalid metadata, incomplete
identity mappings, duplicate matches/frames, preservation of existing records,
stale provider and local evidence, and all-or-nothing batch refusal. Actual
current-account provider reads and production-copy rehearsals are recorded in
the private operational evidence directory, not committed to this repository.

Public interface references:
- https://github.com/openai/codex/blob/main/codex-rs/app-server/README.md
- https://github.com/openai/codex/blob/main/codex-rs/hooks/src/events/user_prompt_submit.rs

The installed CLI's generated JSON schema is the version-specific interface
qualification source. Upstream main is explanatory, not proof that a future
installed version is compatible.
