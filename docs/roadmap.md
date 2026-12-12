# Roadmap

| Milestone | Goal |
| --- | --- |
| v0.1.0 | Isolated source baseline, Git, tests, Windows CI |
| v0.2.0 | Finish native integrations and operational acceptance |
| v0.3.0 | Detached ACPX tracking with exact request correlation |
| v0.4.0 | Cross-source deduplication, recovery and retention |
| v0.5.0 | Dedicated notification identity and safe actions |
| v0.6.0 | Portable installation, upgrade and rollback |
| v0.7.0 | Release hardening and public-readiness review |
| v0.8.0 | First public release (pre-1.0) |
| v0.8.1 | Process identity, structured outcomes, resource metrics, ACPX compatibility |
| v0.8.2 | Opt-in ownership and cancellation, audited recovery and native observation history; release candidate pending release gates |
| v1.0.0 | Stable verified release |

Keep changes in feature branches; use separate worktrees for concurrent agents.
Review code and tests before merging. Deploy only a separately accepted version
to the operational installation, with rollback and explicit scope.
