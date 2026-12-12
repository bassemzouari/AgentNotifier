# Changelog

## Unreleased

## 0.8.2-rc.1 (2026-12-12)

Release candidate for opt-in execution ownership and recovery. v0.8.1 remains
the supported public release. The candidate requires the complete format-3
distribution and an explicit maintenance migration for older bootstraps.

- Preserve superseded unresolved native observations and uniquely correlated late stable-turn evidence. Add a read-only observation report with historical provider receipts; distinguish lifecycle observations from actual session liveness without changing maintenance admission.

- Add explicit reviewed-snapshot interruption reconciliation for departed monitors and exact persisted native terminal-flag inconsistencies. Preserve provider uncertainty, deduplication history, audit receipts and retention exclusions; no replay, notification resend or automatic retirement.

- Add restricted one-shot cooperative ACPX supervisor and durable exact-request cancellation registry; separate provider evidence, force authorization, local termination and verified cleanup. Add read-only interruption assessment. Restricted receipt-only candidate mode; general tool-using and persistent-session cancellation remain unsupported.

- Add strict extended runtime inventory and format-3 distribution support for the experimental ACPX bridge. Explicit journaled bootstrap migration preserves legacy release rollback and refuses unexpected bytes or unsettled work.

- Add opt-in headless native local execution trees with creation-time Windows Job Object ownership, exact-task forced cancellation requests, observed descendant cleanup and conservative interruption reporting. Redirected output only; no persistent ACPX or attached-process termination.

- Preserve attached task identity and unsettled state when the monitor is interrupted or its wait fails. Deduplicate interruption events and report unknown child liveness explicitly.
- Return wrapper exit code 130 for a structured cancellation with a zero child exit code; preserve the actual child exit code and existing nonzero exit precedence.
- Read launched process identity from its retained Windows process handle, including rapid exit, without reopening the PID.

## 0.8.1 (2026-12-12)

Pre-1.0 maintenance release with an explicit status output contract change.

### Compatibility

- Default status schema 2 exposes unverifiable identity as unknown, including nullable `child_observed_running`. Consumers of the 0.8.0 boolean/state contract can request `status --status-schema 1`.
- Structured executions may now return a nonzero wrapper exit code despite a zero child exit code when agent failure or an unverified outcome is detected. Inspect the receipt and verify deliverables independently.

### Changes

- Add opt-in root-process peak working-set and process-commit measurements to headless receipts.

- Refuse attachment ownership transfer when the existing monitor identity is unverified. Status schema 2 exposes uncertainty and unowned queued requests; use `status --status-schema 1` for the legacy projection.

- Recognize ACPX 0.24.0 alongside 0.23.0 for detached queue monitoring; keep unknown versions rejected.

- Distinguish structured agent failure and unverified outcomes from a successful child exit; preserve the child status and return nonzero for confirmed or ambiguous terminal failures. Recognize correlated ACP RPC errors, Codex ACP failure metadata and legacy untagged service-error envelopes without treating tagged model JSON as an error.

## 0.8.0 (2026-12-09)

First public release. Pre-1.0; Windows 11 x64 with Python 3.12 or later.

### Added

- Separate the optional ACPX execution deadline from the submission acknowledgement (120 s) and passive watcher (3600 s) timeouts. `queue` no longer passes an ACPX `--timeout` unless you set one, so requests inherit the effective ACPX configuration. If acknowledgement does not arrive within `--submit-timeout`, the task is recorded as `submission_outcome_unknown` and cannot be recovered by request ID; raise `--submit-timeout` for slow providers and never resubmit automatically.
- Optional detached checksum signature verification for release archives (no published signatures yet).
- Guarded, reversible lifecycle operations: sender retirement and restore, recovery task pause/resume and registration archive/restore, selective detachment of shared native hooks, and receipt-gated archive and restore of portable installations.
- Scoped OpenCode native lifecycle observation.

### Fixed

- Validate ACPX launch arguments before creating a task. A redundant global `--format json` is accepted; other output formats are rejected.
- Forward structured NDJSON output as UTF-8 regardless of the Windows console code page.
- Keep observing the agent protocol after the output consumer disconnects, and return a nonzero wrapper exit if requested forwarding failed.
- Record sanitized launch diagnostics (stage, exception type and numeric OS codes only), and keep a still-running child recoverable when its monitor fails.
- Preserve native ownership validation when an OpenCode owner is present but empty.

### Documentation

- Public README, security policy with private vulnerability reporting, supported-version policy and contributing guide.
- Record native Codex completion acceptance, the persistent-session deduplication limit and the remaining 1.0 acceptance gates.

## 0.7.0-rc.3 (2026-11-30)

Private release candidate.


- Retire and restore disabled sender ownership with a verified external receipt, retaining the Windows sender registration and its settings.

- Archive and restore disabled recovery registrations with external verified receipts and exact reproducibility preflight; preserve application history.

- Add fingerprint-guarded pause/resume of the fixed owned recovery task without deleting its registration or stopping instances.

- Add transaction-backed selective detachment of shared JSON native hooks with reviewed checksums and reversible backups.

- Add explicit, content- and generation-checked reversible archival and restore of quiescent dedicated portable roots.

## 0.7.0-rc.2 (2026-11-30)

Private release candidate. Not a public or stable release.

- Rotate bounded queue recovery by durable selection order and expose per-task recovery diagnostics without replaying prompts or uncertain deliveries.
- Apply scheduled passive-observation backoff and maintain a bounded latest-cycle health record, with process-identity overlap protection.
- Contain each recovery-owned passive worker subtree in a creation-time Windows Job Object; fail closed on launch incompatibility.
- Resolve supported agent executables from explicit local PATH entries with read-only configured Windows PATH fallback and doctor source diagnostics.
- Contain passive ACPX subprocesses launched by original detached and manual watchers, with anonymous-pipe streaming and nested job coverage.
- Add a conservative read-only portable decommissioning inventory; refuse shared or migrated roots and preserve all state.

## 0.7.0-rc.1 (2026-11-29)

- Add the maintainer-authorized MIT license, attribution, SPDX metadata and NOTICE.
- Include verified legal files in the new portable distribution and retain them across installation and upgrade.
- Retain independent verification of the previously published v0.6.0-rc.1 archive.

### Release hardening

- Verify release ZIP inventory, bounded member types/sizes, hashes, committed source and version metadata before publication; add a CI packaging gate.
- Record dependency, privacy, licensing and operational public-readiness gates.
- Record imported-baseline provenance and proposed license pending owner confirmation. Expand CI to Windows Server 2025 and Python 3.13.

## 0.6.0-rc.1 (2026-11-29)

Private portable distribution candidate. Not a stable or public release.

### portable distribution

- Build an allowlisted checksummed Windows x64 distribution from a clean Git commit with a freshly compiled helper.
- Add verified clean-root installation and non-activating upgrade staging, with optional integrations kept explicit.
- Document safe decommissioning and independent archive digest verification; no destructive uninstaller.

### dedicated Windows notification identity

- Add opt-in per-user AgentNotifier sender, create-only registration and history-preserving disable.
- Add fixed Windows notification-settings action, strict XML text handling and selected-sender diagnostics.
- Verify actual wrapper/native delivery under an isolated identity; no production registration.

### bounded recovery cycle

- Add combined read-only recovery preview and explicit bounded apply for acknowledged queues and lost scoped observers.
- Generate an unregistered per-user least-privilege Windows Task Scheduler definition with a console-free action.
- Verify separate-process recovery and duplicate-free repeated cycle; actual scheduling remains opt-in.

### scoped observer ownership

- Scope managed direct and recognized one-shot ACPX native-hook suppression to a live registered task and exact monitor process creation identity.
- Retain suppressed lifecycle evidence and restore native delivery when a scoped owner expires.
- Preserve existing persistent ACPX mute behavior; prevent inheritance of scoped one-shot owner IDs.
- Link suppressed native events to their owner; add guarded explicit interruption recovery and protect scoped retention evidence.
- Verify actual Claude wrapper/native ownership and expired-owner fallback. Persistent request-level deduplication remains unaccepted.

### recovery and retention planning

- Add bounded queue-recover preview and opt-in batch journal recovery; protect live and unverifiable process owners.
- Expose unresolved toast-delivery claims independently of task completion.
- Add read-only history-plan inventory, preserving queue and native deduplication evidence.
- Verify live batch recovery on an authenticated Claude request without resubmission.

### detached ACPX monitoring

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

## 0.1.0 â€” source baseline

- Extract the existing local notification engine and verified OpenCode template.
- Isolate test state and add a repeatable Windows helper build.
- Establish version control, Windows CI, and a documented acceptance boundary.
- Leave production binaries, live hooks, and database unchanged.
