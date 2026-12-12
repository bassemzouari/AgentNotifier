# Portable Windows installation

The distribution is a Windows x64 ZIP with an already compiled WinRT helper.
It requires Python 3.12+ and the Windows runtime components used by that helper;
it does not require a compiler, Git, administrator privileges, pip packages,
Node.js, or any particular coding agent for basic local notifications.
Node.js and ACPX are optional for ACPX monitoring. Agent CLIs and their existing
authentication are required for their respective execution modes.

## Build and verify

From a clean, committed source checkout with the documented Windows compiler:

    New-Item -ItemType Directory -Force dist
    python scripts/package_release.py --version 0.8.2-rc.1 --output dist/AgentNotifier-0.8.2-rc.1-win-x64.zip

The packager reads an explicit allowlist from the exact Git commit and builds
the helper in a fresh temporary source tree. The archive contains no runtime
database, agent settings, credentials, logs, backups, or user-specific registry
configuration. Its manifest lists the source commit and SHA-256 of every
included payload. The packager checks version metadata and independently verifies archive contents
against the commit before publication. It reports the archive SHA-256. Compilation is
repeatable from the identified source, but bit-for-bit reproducibility of the
Windows compiler output is not claimed.

Obtain the expected archive SHA-256 from a trusted release channel independently
of the archive. Compare it before extraction or execution:

    Get-FileHash -Algorithm SHA256 .\AgentNotifier-0.8.2-rc.1-win-x64.zip

A separately trusted source checkout can additionally verify the archive's
exact member inventory, hashes and source provenance without executing or
extracting it (pass the expected SHA-256 and full source commit):

    python scripts/verify_release_archive.py ARCHIVE --sha256 SHA256 --commit COMMIT --source-repo .

The verifier compares nonbinary files to Git, not the compiled binary to
its source; a trusted build and release channel remain necessary. Run the
verifier from the trusted checkout, not an unverified archive.

Only extract a verified, trusted archive into a new, empty directory. The
manifest detects damaged payloads, not publisher authenticity. No code-signing
or automatic network updates are implemented. Do not run an untrusted installer.

## Install

From the extracted distribution:

    $runtime = "$env:LOCALAPPDATA\AgentNotifier"
    python scripts/portable_install.py --root $runtime plan
    python scripts/portable_install.py --root $runtime install
    python "$runtime\bin\agent-notify.py" doctor

Plan validates the manifest, copies allowlisted bytes into a temporary snapshot,
checks the copy against the same manifest, and executes a non-notifying helper
preview from the snapshot. Installation and staging use that verified snapshot,
not the mutable extracted directory. Same-user hostile processes are outside
this integrity boundary.
Install assembles a complete runtime in a sibling temporary directory and
renames it into a new root without overwriting an existing path. No existing
directory is adopted. A pre-existing installation with a different bootstrap
is refused. No hooks, registry keys, scheduler, PATH or services are changed.

Configure native hooks explicitly only after examining the changes:

    python scripts/configure_native.py plan --home "$HOME" --runtime $runtime --agent claude
    python scripts/configure_native.py apply --home "$HOME" --runtime $runtime --agent claude

Keep the transaction ID and backup directory for rollback. Do not configure a
second observer for an already configured agent. Codex hook trust remains a
separate official client operation. Dedicated sender and automatic recovery
are separate optional operations; see their documentation.

## Upgrade and rollback

From a newly extracted verified bundle:

    python scripts/portable_install.py --root $runtime plan
    python scripts/portable_install.py --root $runtime stage
    python scripts/runtime_manager.py --root $runtime status

Stage verifies the incoming payload and the existing bootstrap, and does not
activate it. Use the inspected current generation:

    python scripts/runtime_manager.py --root $runtime activate VERSION --expect-generation N
    python "$runtime\bin\agent-notify.py" doctor

If acceptance fails, inspect the new generation and use the documented
generation-guarded rollback. Back up live state with SQLite's online backup API
before consequential upgrades. Never replace a live database with an old
snapshot as part of ordinary runtime rollback. Compatibility of future database
schema changes must be assessed separately. No automatic bootstrap replacement.

## Decommissioning

A read-only decommissioning inventory is available from a trusted extracted
distribution or source checkout:

    python scripts/portable_install.py --root $runtime --home "$HOME" decommission-plan

It refuses shared home/.agents and migrated legacy roots, verifies the active
runtime and portable legal inventory, reports aggregate unresolved database
state, checks known native configuration files for literal references, checks
the dedicated sender registration and queries the known recovery task.
Malformed/unavailable evidence is reported conservatively. The inventory
does not scan all external references or pinned processes, acquire a
quiescence lock, authorize removal, or change any configuration. A missing
known-task query may also mean access denial. No raw config or prompt content
is printed. Use the reported manual gates before any archival.

Automatic destructive uninstallation is deliberately not provided. External
hook references, active pinned processes, recovery tasks and per-user sender
registrations may outlive the runtime. Roll back this installation's recorded
native configuration transactions, disable its dedicated sender if enabled,
and remove or disable only its verified scheduled task if registered and
authorized. Stop submitting new tasks and verify existing observers and native
turns have settled. Inspect external references and preserve the database and
configuration backups. Only then archive the dedicated installation directory
to a separate location; do not remove shared roots such as ~/.agents or
unrelated directories. Full removal of the Windows sender registration is not
implemented. Preserve Windows notification preferences and history by default.

### Coordinated decommissioning and recovery checklist

This is a reversible operator procedure, not an atomic uninstall command.
Use a trusted source checkout or extracted distribution outside the runtime
being archived. Use the same Windows account and original Python installation.
Keep a protected, separately backed-up evidence directory outside both the
original and archived runtime paths. Do not use the shared or migrated
production installation.

1. Run `decommission-plan`; record the original root, active version and
   generation, the exact installation transactions, and which integrations
   were originally enabled. Back up the installation and external transaction
   records. Stop new submissions and prevent unrelated applications from
   changing the reviewed configuration. Do not stop unrelated agents.
2. If the known recovery task belongs to this installation, pause it using
   the reviewed pause fingerprint. Verify no running or queued instances.
   Otherwise establish that it is absent or unrelated; an unavailable query
   alone is insufficient. Let existing monitored work settle independently.
3. Roll back only the recorded installation hook transactions, or use
   selective detachment where applicable. Record detachment transaction IDs
   and preserve their backups. Refuse unknown, modified or foreign hooks.
4. Disable the owned dedicated sender, if enabled. Verify all pinned
   processes, unsettled database records and external references. Never
   equate a disabled sender with process quiescence.
5. Remove the verified disabled recovery registration, if applicable, using
   its own remove-plan fingerprint and external scheduler receipt. Retire
   owned sender registration using its separate retire-plan fingerprint and
   external sender receipt. Do not reuse one receipt for the other operation.
6. Re-run the decommission inventory. Resolve remaining blockers. Review the
   archive plan and record its generation and tree fingerprint externally.
   For a retired sender supply `--sender-receipt PATH` to both the plan and
   execution. Confirm quiescence only after the manual checks are complete.
7. Execute the archive operation once. Verify the original path is absent,
   the archive sibling exists, and retain all external receipts and backups.
   Do not delete the archive or automatically clean up external records.

For recovery, restore the directory first using its original root, generation
and archive fingerprint. Confirm the original path and runtime integrity.
Restore the sender ownership and disabled scheduler registration separately
using their original receipts and fingerprints. Review/reapply native hooks
or reverse a recorded selective-detachment transaction only where current
configuration still matches. Enable the sender and resume the scheduler only
if they were originally enabled and the operator has verified readiness.
Resume agent submissions last.

If interrupted, stop and inspect the actual state of each subsystem, the
original and archive paths, transaction backups and receipts. A receipt can
exist even when the mutation failed; it is not proof of completion. Re-plan
from the observed state; never blindly replay a mutation or overwrite an
existing path/receipt. No automatic compensation across registry, scheduler,
filesystem and agent configuration is provided. Each successful step must
be verified before proceeding.

### Selective native hook detachment

Exact rollback remains preferred when the configuration is unchanged. For
Claude, Codex, and Antigravity shared JSON configurations with later edits,
the selective detachment operation reconstructs the original installation
using its transaction backup, the original runtime path, and the original
Python interpreter. Both the original and installed byte checksums must match.

    python scripts/configure_native.py detach-plan --home "$HOME" --runtime $runtime --agent claude --transaction INSTALLATION_TRANSACTION
    python scripts/configure_native.py detach --home "$HOME" --runtime $runtime --agent claude --transaction INSTALLATION_TRANSACTION --expect-current-sha256 SHA256

Review the plan and use its expected_current_sha256. Each invocation targets
one adapter. Only complete, unique matching hook groups appended by that
transaction are removed. Modified, duplicated, missing or additional literal
handler references cause refusal. Later unrelated JSON settings and hook groups
are preserved semantically; formatting may change. An originally absent shared
file is retained as valid JSON rather than deleted. Dedicated Copilot and
OpenCode files still require exact rollback or manual conflict resolution.
A preexisting hook is not attributed to a later installation transaction.
The new detachment transaction backs up the current file, preserves its DACL
and can itself be reversed using the existing rollback command.

Quiesce the target application during configuration edits. The installer lock
coordinates AgentNotifier installers, not arbitrary application writers;
checksum checks are not a general filesystem compare-and-swap. The local
transaction is consistency evidence, not an authenticated provenance record.
Do not apply detachment to an installation without authorization.

### Pause or resume the recovery registration

Use the same Python installation and original managed root as the recovery
task definition:

    python scripts/plan_recovery_task.py --root $runtime --operation pause-plan
    python scripts/plan_recovery_task.py --root $runtime --operation pause --expect-fingerprint SHA256

The read-only plan checks the fixed task name, exact bounded recovery action,
working directory, interactive current-user principal and registration
description. Review the fingerprint before making a change. The control
operation refuses running, queued, unknown, changed or mismatched tasks.
It rechecks the exact task XML inside the Windows Task Scheduler COM bridge
before toggling Enabled and verifies that other definition fields are unchanged.

To resume, obtain a new pause-plan fingerprint and use --operation resume.
Resuming may allow Windows to execute an overdue recovery cycle. No direct
Run or Stop calls, task deletion or registration are performed. The original
definition is retained. A new scheduler instance can race with pause; inspect
the returned running_instances and verify quiescence independently. The
installer lock does not serialize unrelated Task Scheduler clients.

A paused task is still an external reference. To remove its registration,
use the separate disabled-registration archival workflow below.

### Remove and restore a disabled recovery registration

    python scripts/plan_recovery_task.py --root $runtime --operation remove-plan
    python scripts/plan_recovery_task.py --root $runtime --operation remove --expect-fingerprint SHA256 --receipt C:/Backups/recovery-receipt.json
    python scripts/plan_recovery_task.py --root $runtime --operation restore --expect-fingerprint SHA256 --receipt C:/Backups/recovery-receipt.json

The task must first be paused and idle. Removal verifies ownership, full
task XML and the readable owner/group/DACL security descriptor, and writes a
create-only, verified receipt outside the installation before deleting the
fixed task registration. Keep that receipt in a protected backup directory.
No audit ACL or explicit security descriptor in XML is supported. Both
removal and restoration first create a uniquely named disabled preflight
registration in the same scheduler folder, verify exact default permissions
and definition (apart from the URI), then remove only that preflight task.
If Windows cannot reproduce the original security descriptor, refuse the
operation. The original task is rechecked after preflight before removal.

Restore requires the original installation path to exist and the same user
and Python interpreter. It uses create-only registration, disabled with
registration triggers ignored; it verifies the exact original XML and
descriptor. Resume separately using a newly reviewed fingerprint.
If any operation fails, inspect the actual registration and retained
receipt before retrying; a failed verification can leave a disabled
registration or named preflight needing manual review. No automatic
overwrite, privilege escalation or destructive rollback is performed.

Task Scheduler history and last-run metadata are not restored by registration
recreation. AgentNotifier's own history/database is not modified. The task
folder and external writers are not globally locked, so preflight and
fingerprints are consistency checks, not proof against a concurrent
administrator. Use only with authorized changes and quiescent applications.

References:
- https://learn.microsoft.com/en-us/windows/win32/api/taskschd/nf-taskschd-iregisteredtask-getsecuritydescriptor
- https://learn.microsoft.com/en-us/windows/win32/api/taskschd/ne-taskschd-task_creation
 Sender registration and Windows notification
history are preserved. Never use these operations on a live installation
unless that change has been explicitly authorized.

### Retire and restore sender ownership

Disable dedicated sender selection first. Stop new notification launches and
verify all pinned processes and external references. For the same managed
installation, use:

    python scripts/configure_toast_identity.py --root $runtime retire-plan
    python scripts/configure_toast_identity.py --root $runtime retire --expect-fingerprint SHA256 --receipt C:/Backups/sender-receipt.json --confirm-quiescent
    python scripts/configure_toast_identity.py --root $runtime restore --expect-fingerprint SHA256 --receipt C:/Backups/sender-receipt.json --confirm-quiescent

The plan checks the fixed per-user registration and exact expected values.
Retirement writes a verified, create-only receipt outside the installation
and replaces only the private AgentNotifierRoot ownership value with a
retirement fingerprint. The sender identity, registry key, permissions,
display name and Windows notification settings are not deleted or edited.
No application history is modified. This avoids promising that deleting a
Windows sender registration would preserve notification history.

Restore requires the same installation path, active version, generation
and Windows user, the original receipt and the exact retired inventory.
It restores ownership but does not enable dedicated notifications. Enable
separately if desired. Restore an archived installation to its original
path before restoring its sender ownership. Keep receipts in a protected
backup directory. The fingerprint is a consistency check, not authentication.

A retained retired registration is reserved, not available for another
installation to claim. Existing enable operations refuse it. The portable
archive plan recognizes it as retired and requires the external receipt via
`--sender-receipt PATH` for both `archive-plan` and `archive`. It validates
the original installation path, user, generation, runtime and exact retired
registry inventory again before moving the directory. A different retired
registration or missing receipt blocks automatic archival. The receipt stays
outside the tree; restore the directory first, then restore sender ownership.
Manual review of all external references remains required. Custom, conflicting or partial
registrations require manual handling. The installer lock does not prevent
arbitrary external registry writers. No automatic registry-key deletion,
preference reset, history deletion or ownership transfer is performed.

### Reversible archive and restore

For a dedicated portable installation only, the archive workflow moves the
complete verified directory to its unused sibling named
<original-name>.agent-notifier-archived. It never recursively deletes or copies
the installation. Keep a separate backup before proceeding.

    python scripts/portable_install.py --root $runtime archive-plan

Review the returned generation and fingerprint. After stopping new launches,
verifying all pinned processes and external references, rolling back owned
native hook transactions, and reviewing sender/scheduler ownership, explicitly
confirm quiescence. If the named scheduler query is unavailable, independently
verify absence of references. If another sender registration exists, verify it
does not refer to this installation. Neither case proves detachment.

    python scripts/portable_install.py --root $runtime --expect-generation N --expect-fingerprint SHA256 --confirm-quiescent archive
    python scripts/portable_install.py --root $runtime --expect-generation N --expect-fingerprint SHA256 --confirm-quiescent restore

Save the original root, generation and fingerprint outside the installation.
Restore moves the identical archived tree back to the original absent path;
it does not reinstate external integrations. Reconfigure those separately.
The operation checks exact known file and directory inventory, hashes every
regular file, rejects reparse points, hardlinks, unknown files, invalid
releases, known active references and unsettled database state. It refuses
existing destinations. It does not remove a sender registration, task or hook.
The digest detects changed contents, not malicious ownership claims. Legacy
or otherwise unsupported layouts require manual review.

The existing runtime does not provide a global lock against old launchers,
agents, arbitrary processes or external configuration changes. These checks
are snapshots, not a proof of exclusive access. The confirmation asserts that
the operator has quiesced the installation; it is not a replacement for that
review. A failed rename is not retried or converted to copy/delete. Recovery
after interruption is to inspect the two sibling paths; never overwrite one
with the other. No deletion, registry writes, or scheduler changes occur.

The existing migrated production root is not a clean portable installation;
do not attempt to uninstall it with this procedure.

## Licensing and notices

The licensed format-2 portable ZIP includes LICENSE and NOTICE. The installer
retains verified copies in legal/VERSION under the installed root, including
across upgrades and rollback. Keep these notices with copies of the project.
The trusted standalone verifier retains support for the original format-1
v0.6.0-rc.1 release inventory; use that release's own installer for its old
archive. Do not overwrite or relabel previously published assets.


## Extended ACPX bridge inventory (format 3)

The release-candidate format-3 ZIP uses a fixed allowlist consisting of format 2's
files plus bin/agent_notify_acpx.mjs and scripts/migrate_bootstrap.py. The
verifier checks every member, checksum, source identity and required legal
notice. Fresh installation supports the extended runtime manifest; upgrading
the known old bootstrap requires the explicit maintenance procedure in
[versioned runtime management](versioned-runtime.md#extended-payload-inventory-and-bootstrap-migration).
The old releases remain selectable through the compatible helper. Current
source builds always include the bridge and migration tool; the old format
remains verifiable for previously built archives. The restricted cooperative
command is an opt-in candidate feature, not a general coding-agent interface.
