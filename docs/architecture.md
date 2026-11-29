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
