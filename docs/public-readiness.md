# Public release readiness

Status: v0.8.0 is the first public release. The owner confirmed
redistribution rights and authorized MIT licensing on 2026-11-29, and
authorized public publication on 2026-12-09 subject to the security, privacy,
licensing and qualification review below. Earlier sections are retained as
historical evidence for the private release candidates.

## v0.8.0 public release review (2026-12-09)

- Privacy: a pattern scan of all 522 objects reachable from every remote
  branch and tag, plus the 20 new objects in the release branch, found no
  private workstation paths, account or host names, personal email addresses,
  network addresses or credentials. Commit authors and committers use GitHub
  noreply addresses. 40 issues and pull requests, their comments, 5 release
  descriptions and all 4 published release ZIPs (including the compiled
  helper) were scanned with the same result.
- Secrets: Gitleaks 8.30.1 over all local and remote refs reported no leaks. actionlint and
  zizmor reported no findings for the CI workflow.
- Dependencies: Python standard library only; no network code in the runtime.
- License: MIT with NOTICE; provenance as recorded in
  [source provenance](source-provenance.md). No new third-party material.
- Support policy and private vulnerability reporting: defined in SECURITY.md.
- Qualification before tagging: local Windows 11 test suite (234 tests,
  4 skipped), three-target hosted CI on the release pull request, release
  archive build with independent verification against Git, and a disposable
  installation from that archive. Required at release: CI on the merged
  commit, an archive built from the tagged commit, and redownload
  verification of the uploaded assets. The release notes record the results.
- Not claimed: code signing, banner/action acceptance, logon/reboot
  recovery and persistent cross-source deduplication. These remain
  [1.0 gates](stable-acceptance-gates.md).

## Evidence at the v0.6.0-rc.1 baseline

- The 29-member release archive matched its trusted SHA-256, manifest, and
  27 nonbinary source files in the tagged commit. The compiled helper was
  verified by digest and actual Windows acceptance, not a reproducible-build
  proof. No archive payload was executed by the new standalone verifier.
- A targeted content scan covered 39 tracked files and 102 distinct historical
  source/document/configuration objects reachable from 28 local commits.
  No matches for the selected private workstation path, account literal,
  machine-name, email-address or local-network patterns were found.
- Gitleaks with all reachable refs reported no leaks (16 nonmerge commits
  scanned). This is not proof that no sensitive data exists. The inspected
  author identities used GitHub noreply addresses.
- AST import inventory found only Python standard-library and project-local
  imports. pyproject.toml declares no third-party Python dependencies.
  This is not a vulnerability scan of external software.

A subsequent targeted metadata scan covered 14 issues/pull requests,
zero issue comments, zero inline review comments, two releases and their two
assets. All returned no matches for the selected privacy patterns. A separate
GraphQL query confirmed 14 pull requests, zero formal reviews, discussions
disabled, and no matching private-data patterns in the repository description
or homepage. These checks are limited to the observed records and patterns;
they do not replace human review or authorize public visibility.

Before any public release, repeat the review on the intended public history,
including commit messages, metadata, all reachable refs, binary assets and
release attachments. Review repository issues, PRs and discussions as well.
Do not publish private deployment logs, workstation configuration or backups.
The owner's GitHub identity and commit history may become public even when
private paths and secrets are absent.

## Dependency and provenance inventory

| Component | Role | Distribution |
| --- | --- | --- |
| Python 3.12+ standard library, SQLite | Core runtime and tooling | User installation, not bundled |
| Windows .NET Framework and WinRT | Notification helper runtime | OS components, not bundled |
| Windows Framework compiler and WinMD metadata | Build only | OS components, not bundled |
| AgentNotifier Python, JavaScript and C# sources | Project code | Bundled allowlist |
| Compiled WinRT helper | Notification delivery | Bundled, built from identified source |
| Git and GitHub CLI | Maintainer operations | Not bundled |
| GitHub Actions checkout and setup-python | CI | Pinned commit references, not bundled |
| Node.js, ACPX and individual agent CLIs | Optional integrations | User-managed, not bundled |

Optional provider authentication and permissions remain the user's responsibility.
ACPX detached monitoring recognizes exactly 0.23.0 and 0.24.0, with isolated
synthetic queue and recovery acceptance for both. Other versions remain rejected;
live cross-version session migration is not qualified. The build and CI environment and
optional installed programs have their own terms and update requirements.
No external provider binaries or credentials are redistributed by the ZIP.

## License decision and source provenance

The owner confirmed redistribution rights and selected MIT. The next private
release candidate carries LICENSE, NOTICE and SPDX metadata. The preliminary
provenance review is not independent legal clearance. Review the initial imported baseline,
subsequent AI-assisted contributions, external sample references, generated
files and any copied/adapted code. Record source URLs, applicable terms and any
required notices. A clean secret scan and standard-library-only imports are
not a copyright or license clearance. No formal third-party notices inventory
or rights clearance is claimed.

See [source provenance and licensing decision record](source-provenance.md)
for the detailed source ledger, external references, selected MIT license
and remaining publication gate.

## Compatibility expansion

The expanded CI matrix passed all six pull-request checks and all three
post-merge jobs for commit 7517b5bcc2d46c957e17820a978b717e519247ba
(run 46277754338): Windows Server 2022 with Python 3.12, and Windows Server
2025 with Python 3.12 and 3.13. These are build and automated-test acceptance
claims, not universal interactive compatibility claims. The matrix runs helper
compilation, the isolated regression suite and the archive packaging verifier.
It does not prove interactive Windows 11 banners, logon behavior or native
agent authentication. Windows 11 x64 with Python 3.12 remains the actual
production-tested environment. ARM64, older Windows releases and other
Python versions are not operationally accepted.

## Release gate

- Owner confirmed redistribution rights and authorized MIT; license and notice
  included in the candidate. Independent provenance/legal clearance is limited.
- Required: separate public publication approval and final review of public repository data.
- Required: independent source and artifact integrity check, release-version
  metadata agreement, CI tests and portable ZIP build for the exact commit.
- Required: accurately scoped compatibility and notification delivery claims.
- Pending: Codex live acceptance (deferred), actual button click/banner,
  logon/reboot recovery, and wider Windows and Python compatibility.
- Arbitrary persistent-session cross-source deduplication is unsupported:
  the live competing-submission counterexample in PR #35 demonstrates that
  request-scoped journal identities do not prove exclusive native ownership.
- Reversible decommissioning now has guarded sender retirement, scheduler and
  hook detachment, receipt-gated archive/restore, and a documented procedure.
  Hosted registry/filesystem acceptance is not a complete live production
  teardown; operator quiescence and manual review remain mandatory.
- Optional detached checksum signature verification is integrated (PR #37).
  Real publisher authentication still requires an approved signing identity,
  protected custody, independently distributed trust anchor and rotation policy.
  Existing releases are unsigned; see [release signatures](release-signatures.md).
- See [stable acceptance gates](stable-acceptance-gates.md) for the remaining
  controlled interactive tests, evidence requirements and owner decisions.
- Pending: define supported versions, security reporting/contact and update
  policy before public stable release. Proposed support scope and reporting
  workflow are documented in SECURITY.md; owner approval is still required.

Do not treat an optional feature's documented limitation as an acceptance pass.
Keep production and test state separate. No automatic installation, registry
changes, scheduling, uploads of local configuration or public visibility
changes are performed by the release verifier.
