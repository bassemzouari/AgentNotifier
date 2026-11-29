# Changelog

## Unreleased — v0.2.0 development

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
