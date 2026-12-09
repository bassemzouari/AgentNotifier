# Stable release acceptance gates

Status as of 2026-12-09: v0.8.0 is publicly released as a pre-1.0 version.
These gates remain the conditions for a stable 1.0 release. Workstation
acceptance below was observed on installed runtime 0.7.1-dev.6 (generation 33).
This is an evidence and decision checklist, not authorization to deploy,
publish, provision credentials, change the scheduler, or interrupt Windows.

## Established baseline

- Private v0.7.0-rc.3 is published at b2c39fba2764fa58f198487ddbe6264d7764bc8a.
  Six pre-merge and three post-merge checks passed. The final 31-member ZIP
  was independently verified against Git (29 source files), installed in
  disposable state and tested. Actual notification history was confirmed
  on the identical pre-merge source tree. Uploaded assets were redownloaded
  and verified before publication.
- PR #37 integrated optional detached signature verification at 25fc54a.
  Real archive acceptance used a disposable signing identity. Three hosted
  environments executed the signature test; post-merge CI passed.
  This does not sign any existing release or establish a real trust anchor.
- PR #38 aligned OpenCode owner presence with native validation at ee92ad3.
  Six PR checks passed; subsequent main CI passed.
- The production version is independent of the portable release. Read-only
  recovery-health confirmed a settled, empty scheduled cycle. Task Scheduler
  operational logging was disabled, so trigger provenance is unverified.

## Controlled acceptance and decisions

| Gate | Observable pass condition | Prerequisite |
| --- | --- | --- |
| Visual notification and fixed settings action | Fresh fixture toast in intended interactive desktop, correct text/banner and action; clicking opens Windows notification settings without changing settings | Dedicated authorized test desktop or coordinated user interaction; no personal foreground automation |
| Logon trigger | Task-specific scheduler event proving logon origin, matching execution and fresh settled recovery cycle | Explicit approval for temporary diagnostic configuration and controlled logon; capture prior settings and restore them |
| Reboot recovery | New boot boundary, fresh logon-triggered invocation, isolated known orphan recovered exactly once without prompt replay; preserved state | Explicit maintenance window and recovery plan; prefer disposable Windows environment |
| Codex native completion (accepted on workstation) | Official client trust accepted; authenticated synthetic turn produced exactly one history-confirmed completion | Repeat for other supported versions or materially changed hook definitions; permission and interrupt behavior remain unaccepted |
| Signing | Independently trusted publisher public key and verified signature on exact release artifact; documented key custody, revocation and rotation | Owner-approved signing policy and secure key provisioning |
| Support and distribution (decided for 0.8.x) | Explicit supported OS, Python and agent versions, reporting channel, update and rollback policy | Recorded in SECURITY.md and README.md; revisit for 1.0 |
| Public release (done for v0.8.0) | Final exact-tag privacy, provenance, license, CI and artifact review; explicit publication approval | See [public readiness](public-readiness.md) |

## Workstation acceptance update (2026-11-30)

- Codex CLI 0.172.0: the client reported all four configured AgentNotifier
  hooks enabled and initially untrusted. A bounded authenticated read-only
  one-shot turn completed without a matching native event. After the owner
  approved the hooks via the official UI, a fresh hooks/list query reported
  all four trusted, with no configuration errors. A new synthetic ephemeral
  turn returned the exact requested response, exited zero and invoked no
  model tools. Its exact thread ID mapped to one settled native session
  (sequence 1) and one turn_completed event, delivery history-confirmed.
  No trust override was used. This establishes one-shot completion on the
  installed runtime, not acceptance of every native hook event or IDE.
- Anode 0.11.4 child session 2 was ready, with its lease available. The
  same installed dedicated sender was enabled and history-readable in
  personal session 1, but CreateToastNotifier in child session 2 failed
  with HRESULT 0x803E0105 (notification platform unavailable). Both sessions
  had running Windows notification user services. No fixture registration
  or service changes were made. The child submission failed and the lease
  was released. The underlying Windows cause remains unestablished.
  Visual/action acceptance requires another suitable desktop or coordinated
  user interaction; do not infer general RDP incompatibility.

Do not infer a logon trigger from the task's latest exit code alone. A fresh
cycle ID with UTC start/finish and a changed boot time establishes freshness,
not trigger provenance. Do not infer a visible banner or clicked action from
history confirmation. A nonempty recovery fixture must not create or replay
real agent prompts. Preserve the active runtime, hook configuration, task
registration, external processes and database. Record redacted observations
rather than raw personal event logs.

Arbitrary persistent cross-source deduplication remains unsupported because
independent native submissions can occur inside the same ACPX journal interval.
Do not implement timestamp or prompt-text matching as an ownership heuristic.
The maintained scope can explicitly exclude unsupported optional integrations,
but this does not turn missing acceptance into a passing test.

Before any new candidate, pin a clean source commit, reconcile version
metadata, test the exact source and package, verify the installed artifact,
and independently confirm uploaded bytes. Do not overwrite the rc.3 assets.
