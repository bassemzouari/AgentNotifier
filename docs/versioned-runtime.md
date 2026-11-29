# Versioned runtime management

The runtime manager stages local Windows builds into a new, explicit installation
root. It never adopts an existing unmanaged directory or modifies the current
legacy production installation. Native agent configuration is managed separately.

## Initialize, stage and activate

From the repository root, with Windows and Python 3.12+:

    python scripts/build_toast.py
    $root = Join-Path $env:LOCALAPPDATA 'AgentNotifier'
    python scripts/runtime_manager.py --root $root init
    python scripts/runtime_manager.py --root $root stage 0.2.0-dev.1
    python scripts/runtime_manager.py --root $root status
    python scripts/runtime_manager.py --root $root activate 0.2.0-dev.1 --expect-generation 0

The example version is a local development label, not a published release.
Choose an unused version for different contents. Stage copies only the two
runtime Python files and the compiled WinRT helper. SHA-256 inventories cover
those files and the stable bootstrap. Repeated staging of identical contents
is a no-op; reusing a version with different contents is refused.

## Use the selected version

    python "$root\bin\agent-notify.py" doctor
    python "$root\bin\agent-notify.py" status --active
    python scripts/configure_native.py plan --home $HOME --runtime $root --agent claude

Apply configuration only after reviewing the plan and authorizing migration.
A legacy hook pointing to a different runtime is deliberately treated as a
conflict. Do not create duplicate native observers. Codex's supported hook
review is still required.

The two stable Python launchers validate the selected release before dispatch,
and pin that release for the invocation. The launcher checks the bootstrap helper hash before executing its exact source bytes. Missing, corrupted or unloadable helpers return neutral output for native hooks. State lives in the installation's
notification-state directory; the dispatcher overrides inherited state-directory
settings. Agent configuration points to the stable launcher, not a versioned
directory. Do not invoke payload scripts directly or edit staged releases.

## Upgrade and roll back

    python scripts/runtime_manager.py --root $root stage 0.2.0-dev.2
    python scripts/runtime_manager.py --root $root activate 0.2.0-dev.2 --expect-generation 1
    python scripts/runtime_manager.py --root $root rollback --expect-generation 2

Read status for the actual generation rather than copying example numbers.
Activation and rollback use an installer lock and a generation precondition.
The pointer is written to a flushed temporary file and atomically replaced.
Already-running invocations retain the original release. Rollback selects
the verified previous release, even if the current payload is damaged.
All versions use the same local database. Runtime rollback does not roll
back database schema or event history: only backward-compatible schema
changes are supported by this mechanism. Bootstrap upgrades, incompatible
schema migrations, automatic deployment and release garbage collection
remain future work. Old versions must be retained while tasks may use them.

An invalid active release causes ordinary CLI dispatch to fail. Native hooks
return neutral output instead of interfering with an agent's decisions.
Review status and roll back; there is no automatic fallback to unknown code.
An interrupted stage can leave an unpublished .stage-* directory; it is not
selectable. Inspect and clean only confirmed abandoned staging directories.

## Trust boundary

Checksums detect accidental changes, not a malicious same-user writer who
can modify both code and manifests. Stage only trusted, reviewed sources and
locally built binaries in a protected user-owned directory. This is not a
signed package manager, sandbox or Windows privilege boundary. The version
label is supplied by the operator, not proof of Git provenance. No network
access, credential handling, service registration or changes to PATH occur.

## Acceptance

Fifteen automated runtime tests cover initialization, staging, activation,
rollback, locking, generation conflicts, damaged payloads, stable hook
registration and in-flight version pinning. A disposable Windows installation
also exercised the actual compiled helper, SQLite state continuity, all
five fixture hook registrations, activation and rollback, and native replay
deduplication. The operational installation remained unchanged. These tests
are not live authenticated-agent or production migration acceptance.

During legacy adoption, each stable dispatcher validates its own launcher and shared helper; runtime-management operations still verify all bootstrap files. See legacy-migration.md for the bounded observer-compatible transition.
