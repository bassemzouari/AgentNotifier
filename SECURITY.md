# Security

Keep runtime state, credentials, agent configuration, personal paths, transcripts,
logs, and backups out of Git. Native lifecycle payloads are untrusted; the
observer must not authorize actions or execute commands supplied in payloads.
Use explicit argument arrays, scoped permissions and supported authentication.

The project is private during development. Report security problems privately
to the repository maintainer. Public release requires a separate security and
licensing review. Current Windows application identity, hook trust, and
session-isolation limitations are documented in the architecture and acceptance
notes.

Release artifacts must be independently checked using a trusted expected
SHA-256 before extraction. The maintainer-side verifier checks the same bytes
for inventory, manifest, source and version agreement without executing ZIP
contents. The digest-only mode is not code signing or publisher authentication.
The source checkout also supports optional detached checksum signatures using
an independently trusted OpenSSH executable and publisher trust anchor.
No published release has a publisher signature yet. See
docs/release-signatures.md and docs/public-readiness.md in the source checkout.

## Proposed support scope

Until a stable release is approved, all versions are private release candidates
or development builds. No guaranteed maintenance duration, response time or
automatic update service is offered. The licensed private portable candidates
remain subject to independent acceptance before installation.

- Windows 11 x64 and Python 3.12: operationally tested on one workstation.
- Windows Server 2022 / Python 3.12 and Windows Server 2025 / Python 3.12
  and 3.13: automated build, test and archive checks passed on the
  release-hardening development commit. Interactive delivery is not established
  by those CI results.
- Detached ACPX queue monitoring: exact request tracking tested with ACPX
  0.23.0 and Claude. Other adapters and versions require separate acceptance.
- Other OS/architecture combinations, arbitrary persistent-session
  deduplication, interactive Codex permission/cancellation events,
  logon/reboot behavior and visible notification actions: not fully accepted.
  Native Codex 0.172.0 one-shot completion was history-confirmed after
  official hook approval on the installed workstation runtime.

The maintainer should review and approve a supported-version policy and private
reporting channel before making the repository public. Do not infer guaranteed
support for every version allowed by the installer's minimum requirements.

## Reporting and triage

For a security concern, contact the maintainer through an already established
private channel. Do not create a public issue containing exploit details or
private runtime information. No new public contact endpoint or response-time
commitment is established by this document.

Provide the release/version, affected component, minimal reproduction,
expected and observed behavior, and redacted diagnostic output. Include
relevant process/notification state only when necessary. Never include agent
tokens, full native payloads, conversation transcripts, task databases,
credentials, personal paths or unredacted backups.

For maintainers: reproduce in isolated state, assess affected versions and
integrity of the release artifacts, add regression tests, use reviewed changes
and publish a new version only after acceptance. Do not silently replace
published release bytes or automatically replay notification deliveries or
agent prompts. Keep rollback guidance and any unresolved impact accurate.
