# Changelog

## Unreleased - recovery and retention planning

- Add bounded queue-recover preview and opt-in batch journal recovery; protect live and unverifiable process owners.
- Expose unresolved toast-delivery claims independently of task completion.
- Add read-only history-plan inventory, preserving queue and native deduplication evidence.
- Verify live batch recovery on an authenticated Claude request without resubmission.

## Unreleased - detached ACPX monitoring

- Add explicit named-session queue submission and detached request-correlated passive journal monitoring for ACPX 0.23.0.
- Retain submission intent and acknowledgement receipt; allow exact-receipt recovery without resubmission.
- Keep uncertain outcomes recoverable and distinguish terminal cancellation, failure and abnormal stop.
- Verify two real detached Claude requests, each with one Windows-history-confirmed completion.

## 0.2.0-rc.1 (2026-11-29)

- Add observer-compatible adoption that preserves notification handling between launcher replacements.
- Verify actual production cutover, Windows delivery, rollback, and reactivation without restarting persistent agent servers.
- Reverify native Claude Code, Copilot CLI, OpenCode, and Antigravity terminal notifications after deployment.

- Add guarded legacy adoption with original runtime backups, verified SQLite snapshot, shared-state rollback release, and interrupted-cutover recovery.

- Add a versioned runtime store, stable verified dispatchers, generation-guarded activation and rollback.
- Verify shared-state continuity and hook replay deduplication across runtime switches in a disposable installation.

- Add explicit-target native hook plan, apply and guarded rollback tooling.
- Preserve existing Windows DACLs and protect staged configuration backups.
- Reject ambiguous JSON, foreign hooks and modified rollback targets.
- Reject delayed events for previously observed stable turn identities.
- Add fixture-only installer, ACL, process locking and lifecycle regressions.

## 0.1.0 — source baseline

- Extract the existing local notification engine and verified OpenCode template.
- Isolate test state and add a repeatable Windows helper build.
- Establish version control, Windows CI, and a documented acceptance boundary.
- Leave production binaries, live hooks, and database unchanged.
