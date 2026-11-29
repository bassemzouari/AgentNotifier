# Legacy migration

The migration tool is for the existing shared notification installation with
three known runtime files and a notification-state/tasks.sqlite3 database.
It does not adopt arbitrary existing directories or rewrite agent configuration.
The installation root and both Python entry point paths stay unchanged.

## Maintenance boundary

The ordinary --quiescent mode is NOT a live migration. Close affected agent sessions normally, let
wrapped tasks finish, stop new notification launches and coordinate all
orchestrators before applying or recovering a migration. A zero count of
unfinished task rows and active native turns is necessary but not sufficient:
idle agent sessions may produce later events. The explicit --quiescent flag
is an operator confirmation, not proof that all agents are closed.

The tool never kills processes or bypasses native Codex hook trust.
Do not use it while other maintenance tools or manual edits operate on the root.

## Plan and prepare

From a reviewed checkout with a locally compiled helper:

    python scripts/build_toast.py
    $root = Join-Path $HOME '.agents'
    python scripts/migrate_legacy.py --root $root plan
    python scripts/migrate_legacy.py --root $root prepare 0.2.0-dev.3

Plan reads the known files, checks supported legacy source declarations,
database integrity, unfinished tasks, native turns and reserved path collisions.
Preparation creates a private local journal under
notification-state/runtime-migration. It does not replace legacy launchers
or create the managed installation's active pointer. It includes:

- Exact original Python scripts and executable, with checksums.
- A verified SQLite online backup of the legacy database.
- A prepared managed runtime containing the candidate and a rollback release.

The rollback release is called 0.0.0-legacy. It is not a published version.
Its scripts differ from the original only in the known database declarations:
they resolve the shared state directory from the fixed installation/releases/version layout, independently of environment overrides. The exact original
bytes are retained separately for recovery of an interrupted cutover.
Unknown legacy declarations are refused rather than guessed.

## Adopt, verify, activate

Only after coordinating the maintenance window:

    python scripts/migrate_legacy.py --root $root apply --quiescent
    python "$root\bin\agent-notify.py" doctor
    python scripts/runtime_manager.py --root $root status
    python scripts/runtime_manager.py --root $root activate 0.2.0-dev.3 --expect-generation 1
    python "$root\bin\agent-notify.py" doctor

Apply first installs the managed store on the adapted legacy version.
Activate the candidate separately only after checking legacy dispatch and state.
Use the actual status generation, not stale example values.
The database stays in its original location throughout. The existing root
toast executable remains present; each managed release has its own helper.

The journal and original backup remain after adoption. Do not delete them
or copy them into Git. No database snapshot is restored automatically:
doing so would discard later notification records.

## Interrupted migration and rollback

If adoption stops partway through, keep the affected sessions closed.
Resume using apply --quiescent, or restore the exact original entry point bytes:

    python scripts/migrate_legacy.py --root $root recover --quiescent

Recovery before completion preserves prepared files and returns the journal to
the prepared phase. Reapply to finish adoption. It checks original and installed
hashes and refuses unrelated modifications; a missing or externally damaged
target can require manual recovery from the original backup. Changes span
multiple individually atomic file replacements, not one atomic directory swap.
A mixed bootstrap may be unavailable during an interrupted cutover.

Once adoption is complete, use the managed runtime's generation-guarded rollback:

    python scripts/runtime_manager.py --root $root rollback --expect-generation 2

This returns execution to the adapted legacy release without discarding newer
records. Completed adoption cannot be undone using the interrupted-migration
recover command. Full removal of the managed store is not implemented.
Only backward-compatible database schemas are supported.

Migration and managed activation serialize on the installation lock.
Legacy observers do not honor this lock, so operator quiescence remains
essential. Checksums are local integrity checks rather than signatures or
protection against malicious same-user modification.

## Acceptance

Sixteen fixture tests cover read-only planning, exact backup preservation, state
continuity, recovery after partial cutover, collision and changed-file
refusal, database activity checks, and cross-process locking.

A disposable Windows installation using copies of the actual legacy runtime
files and a newly created synthetic database passed legacy adoption, candidate
activation, actual Windows notification history confirmation and rollback.
Both pre- and post-migration task records remained accessible via the same
database. No per-release state directory was created. Production was examined
with the read-only planner and health command; production cutover has not
been performed.

## Keeping persistent application servers open

The reviewed transition-compatible bootstrap also supports
`apply --keep-servers` for this specific legacy installation. It checks
the prepared bootstrap against the reviewed checkout and still requires no
unfinished wrapped tasks or recorded active native turns at entry. Do not use
it for arbitrary legacy implementations, incompatible database changes,
or simultaneous configuration maintenance.

The two launchers validate their own bootstrap and shared helper independently.
Both old and new entry points continue selecting the legacy behavior during
adoption, with one database. A legacy wrapper which imports the replaced native
module receives the verified adapted legacy module, even after later activation.
The manager itself still checks the entire bootstrap before activating a version.
If an atomic replacement fails, inspect and resume; neither killing the
persistent servers nor deleting the journal is necessary. A previous preparation
with the older bootstrap cannot be used in this mode.

This is not a guarantee of zero lost notifications under every possible Windows
sharing failure, forced termination, or concurrent external edit. It preserves
agent processes and avoids the previously identified mixed-bootstrap failure.
Use the quiescent recovery mode only when its documented conditions hold.

Production acceptance: the observer-compatible cutover, activation, actual toast, rollback and reactivation passed on 2026-11-29. The observed persistent servers survived with unchanged process identities. See acceptance.md for scope and remaining limits.
