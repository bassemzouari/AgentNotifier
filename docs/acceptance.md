# Acceptance at extraction

Prior operational Windows notification-history evidence (2026-11-29):
native Claude Code, Copilot CLI, OpenCode, and Antigravity terminal stop;
blocking ACPX Claude completion and Codex failure. Earlier implementation
also verified authenticated Codex completion and an ACPX timeout.
The original suite contained 17 passing automated tests.

These observations describe the source installation, not a fresh installation
from this repository. CI and local checkout tests must establish their own
results. Visible banners were not independently verified.

Outstanding: new Codex native hook review and successful turn acceptance,
detached ACPX queue tracking, interactive intervention/cancellation,
persistent owner deduplication, restart recovery, dedicated application
identity, and notification click actions. Other ACPX adapters remain
individually untested. No claim of universal integration.

## Release candidate 0.2.0-rc.1

- Windows local and GitHub CI regression suite: 65 passing tests.
- Disposable installation: both entrypoints used between atomic replacements,
  actual Windows notification history confirmation, interrupted adoption
  recovery, and shared database continuity.
- Production: adopted legacy runtime, activated candidate, produced actual
  Windows-history-confirmed notification, rolled back to the verified legacy
  release, and reactivated the candidate. All pre-existing record identities
  remained present; native hook configuration and original helper unchanged.
  All six observed application-server and tunnel process identities survived
  the cutover. A live read-only gateway tool invocation passed before and after.
- Authenticated post-cutover native one-shot tasks: Claude Code, Copilot CLI,
  OpenCode (turn_completed), Antigravity (turn_stopped); each produced one
  history-confirmed notification.
- Candidate runtime built from commit 95c5535d0a909bcbe8249fad9ddc294882385b8b.
  Release metadata changes do not modify the deployed runtime payload.

Outstanding: native Codex hook trust review and successful post-cutover
authenticated turn (not retried during quota limit); real interactive
intervention, cancellation and authentication-event acceptance; detached ACPX,
arbitrary IDE/desktop integration, restart behavior, notification banners and
dedicated identity. Prior production tests do not establish general zero-loss
migration or universal agent compatibility. This is a private prerelease.

## Detached ACPX development acceptance

80 local tests passed. Two distinct detached Claude requests in a single
owned session each settled from the matching journal terminal event with
one history-confirmed notification. A third request verified watcher
timeout, uncertainty notification, reattachment to the same request,
completion notification and duplicate-free replay. All fixture sessions
were closed. Independent review identified acknowledgement persistence
and submission deadline defects; both corrected and regression-tested.
Other adapters, pre-dispatch cancellation, reboot recovery and cross-source
deduplication remain unaccepted.

## Recovery and retention development acceptance

90 local regression tests passed. A real authenticated Claude task with a
one-second watcher was recovered by queue-recover from its exact acknowledged
request; interruption and completion notifications were both history-confirmed,
and the owned ACPX session was closed. Preview tests confirmed that active and
unverifiable owners are not taken over and that no database is created by a
preview. History planning is read-only. Cross-source suppression, scheduled
automatic recovery and retention deletion remain unaccepted.

## Scoped observer ownership development acceptance

An authenticated direct Claude run with a task-local hook recorded one
Windows-history-confirmed wrapper completion and one suppressed-owner native
completion. An expired owner identity no longer suppressed a synthetic later
native turn. A separate authenticated persistent Claude ACPX probe exposed
no agent-session ID and no observed native-session changes; its owned session
closed successfully. This is not a universal cross-source deduplication claim.
Previously inherited legacy flags, persistent request attribution, and other
adapter-specific behavior remain limitations.

Independent review identified a lost-owner terminal evidence gap and persistent
mute regression. Durable ownership links and guarded interruption recovery
address the former; existing persistent mute semantics are retained. No native
completion replay or automatic recovery scheduling is claimed.

Final local acceptance: 99 regression tests passed. A separate-process
Windows fixture exited its observer before recording the wrapper result.
Guarded recovery produced one history-confirmed interruption notification,
retained the linked native event, and rejected duplicate claims.

## Bounded recovery-cycle development acceptance

The console-free managed fixture action passed empty-state and real-process
lost-observer recovery. Repeated recovery preserved one history-confirmed
interruption notification. The unregistered task definition was parsed by
Windows Task Scheduler COM and verified against the current user identity,
least privilege, two triggers, 15-minute cadence, IgnoreNew, 10-minute limit
and no wake. No scheduler registration, restart or actual logon test was done.
The initial PowerShell planning implementation was blocked by execution policy;
it was removed and replaced with a Python XML generator without policy changes.

## Dedicated identity development acceptance

Unique temporary identities passed actual Windows history verification. A
managed fixture verified create-only registration, idempotent enable, refusal
of existing registration, wrapper and synthetic native delivery, and disable
without losing database history. Fixture history and registry entries removed.
No production sender switch. Fixed Windows settings action XML validated;
actual click, visual banner, arbitrary task actions and broad OS compatibility
remain unaccepted.

## Portable distribution development acceptance

An actual 29-file Git-derived ZIP was verified and installed in a disposable
root with spaces. The prebuilt helper delivered a history-confirmed fixture
notification. Bundled native configuration for four agents was applied and
rolled back in an isolated home. A distinct synthetic version tested staging,
activation and rollback while preserving the task identity; archival of the
fully detached fixture preserved SQLite history. Independent Copilot review
identified a verification-to-copy race; snapshot verification and regression
tests address it. No production configuration, sender or schedule was changed.

## Private v0.6.0-rc.1 release scope

127 local tests passed, with corrected snapshot-integrity tests and a
second extracted-archive acceptance. Production currently uses the same
notification-engine source as v0.5.0-dev.1; portable installation changes
are tooling-only. A production version switch is not required for this
release. Outstanding: live Codex acceptance, native persistent-session
correlation, actual notification-button interaction and banners, actual
logon/reboot triggers, broader Windows compatibility, destructive uninstall,
code signing and public licensing review. Keep the repository private.


## Private v0.7.0-rc.2 candidate scope

The integrated development baseline at 39fa36d includes 169 passing local
regression tests and six successful PR #23 compatibility jobs. PRs #18-22
added durable fair recovery selection, backoff, latest-cycle diagnostics,
creation-time Windows job containment, executable discovery fallback and
nested/independent detached passive observer containment. PR #23 adds a
read-only portable decommissioning inventory.

Production Windows 11 acceptance of the notification payload was completed
at source commit 8510349: 162 local tests, three post-merge CI jobs, isolated
direct and nested passive ACPX observations, and generation-guarded activation,
rollback and reactivation. Existing task and native-session history was
preserved; a fresh scheduled empty cycle exited successfully. The later
installer-only change does not require production reactivation.

Disposable portable inventory acceptance verified byte-preserving inspection,
shared-root refusal, aggregate state, and the actual Windows sender and
scheduler queries. It does not authorize removal or prove quiescence.

Outstanding: exact persistent native-to-ACPX turn correlation, authenticated
Codex testing, nonempty scheduled production containment, actual visual
banner/action interaction, reboot/logon acceptance, complete uninstallation,
signing and final public-readiness review. No public release is authorized.
The candidate must still pass its own exact-commit CI, archive integrity and
extracted-archive acceptance before private distribution.

## Sender retirement hosted Windows acceptance

PR #29 adds an explicitly opted-in test on disposable GitHub-hosted Windows
runners. It creates a unique synthetic AppUserModelId registration and a real
managed installation in a temporary directory, checks conflicting inventory,
retires and restores the ownership marker using the actual winreg backend,
compares the readable registry security descriptor before and after both
transitions, checks the external receipt and synthetic history, and removes
only its own fixture leaf. The fixed production sender is never modified.
Ordinary local regression runs skip this test; explicit opt-in outside the
hosted environment fails. CI results must be inspected for actual execution,
not just a successful skipped test. This does not exercise the user's live
sender, Windows notification history/UI, custom ACL variants or SACL auditing.
The previously declined workstation mutation is not retried.

First hosted attempt (`fdb7bfb`): all six jobs reached the new test but
failed at the initial PowerShell Get-Acl query, before retirement. The
fixture registration and exact value read had succeeded. Replace the
provider subprocess with native RegGetKeySecurity using READ_CONTROL and
owner/group/DACL information; compare the self-relative descriptor bytes.
The exact provider error was not retained by the initial test. New CI
must establish the actual acceptance result; no production test is implied.

PR #29 corrected head 0757f68 passed all six compatibility checks, with
actual registry retirement/restoration and unchanged native owner/group/DACL
on three hosted OS/Python combinations. Integrated in 01c284c.
PR #30 extends the same hosted fixture to include receipt-gated filesystem
archive and restore of a managed installation with a real muted SQLite task,
checking every file byte before/after, the receipt, and registry state/ACL.
Hook and scheduler inventory are mocked in this combined fixture; no claim
of a full live multi-integration teardown or Windows toast history acceptance.

## Private v0.7.0-rc.3 preparation

The integrated baseline ede3638 includes PRs #24-35, with guarded reversible
external integration lifecycle operations, scoped native OpenCode observation,
and reproducible persistent correlation acceptance. The competing fixture
was revalidated in 62.643 seconds: one ACPX request interval contained both
native parents. Arbitrary persistent-session cross-source deduplication is
therefore explicitly unsupported, not accepted. Existing queue and native
notification behavior is retained. No production switch or public publication
is planned as part of this private candidate preparation.

Required before private distribution: exact candidate commit CI, clean
source-derived archive and verification, isolated extracted-archive testing,
and accurate compatibility claims. The outstanding interactive Windows,
provider authentication, signing and public review gates remain in force.

## Workstation acceptance update (2026-11-30)

Native Codex 0.172.0 authenticated one-shot completion passed after official
owner hook approval on installed runtime 0.7.1-dev.6. The exact native
session correlated to one history-confirmed completion. Visual banners,
button interaction, interactive permission/cancellation events and actual
logon/reboot recovery remain unaccepted. See [stable acceptance gates](stable-acceptance-gates.md)
for the controlled observations and their limits.

## v0.8.1 runtime qualification

The development runtime payload underlying this release was qualified on
Windows 11 x64 with Python 3.12. The complete local suite ran 277 tests
(273 passed, 4 skipped); skipped cases require opt-in OpenCode fixtures or
a disposable hosted registry environment. Independent review findings
were resolved. Two competing attachment processes, access-denied identity,
PID reuse and lost-monitor recovery passed. Native process observation
confirmed that an exited process may retain its creation token and a
signaled handle even when its executable-image query fails.

The development archive was independently verified, installed in isolation,
and exercised with six concurrent muted synthetic executions. All six
settled once with distinct identities and SQLite integrity intact.
Isolated activation, rollback and reactivation passed. The same payload
was activated in the maintainer's versioned runtime after an online backup;
post-activation smoke, doctor, integrity and record-identity preservation
checks passed. This is not a reboot, visible notification, long-duration
load, or universal live-agent acceptance result. Release metadata and
exact tagged distribution are subject to separate CI and artifact gates.
