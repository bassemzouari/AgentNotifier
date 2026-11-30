# Stable release acceptance gates

Status at integrated source ee92ad3 (2026-11-30): private development.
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
  Six PR checks passed; post-merge CI was pending at this checkpoint.
- The production version is independent of the portable release. Read-only
  recovery-health confirmed a settled, empty scheduled cycle. Task Scheduler
  operational logging was disabled, so trigger provenance is unverified.

## Controlled acceptance and decisions

| Gate | Observable pass condition | Prerequisite |
| --- | --- | --- |
| Visual notification and fixed settings action | Fresh fixture toast in intended interactive desktop, correct text/banner and action; clicking opens Windows notification settings without changing settings | Dedicated authorized test desktop or coordinated user interaction; no personal foreground automation |
| Logon trigger | Task-specific scheduler event proving logon origin, matching execution and fresh settled recovery cycle | Explicit approval for temporary diagnostic configuration and controlled logon; capture prior settings and restore them |
| Reboot recovery | New boot boundary, fresh logon-triggered invocation, isolated known orphan recovered exactly once without prompt replay; preserved state | Explicit maintenance window and recovery plan; prefer disposable Windows environment |
| Codex native integration | Official client trust accepted and authenticated synthetic turn produces one expected lifecycle notification | Available provider quota and official user trust flow; no policy bypass |
| Signing | Independently trusted publisher public key and verified signature on exact release artifact; documented key custody, revocation and rotation | Owner-approved signing policy and secure key provisioning |
| Support and distribution | Explicit supported OS, Python and agent versions, reporting channel, update and rollback policy | Maintainer decision |
| Public release | Final exact-tag privacy, provenance, license, CI and artifact review; explicit publication approval | All required gates within approved scope |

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
