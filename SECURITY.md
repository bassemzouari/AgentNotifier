# Security policy

## Supported versions

| Version | Supported |
| --- | --- |
| 0.8.x (latest release) | Yes |
| Earlier versions and release candidates | No |

AgentNotifier is maintained on a best-effort basis by one maintainer. Fixes
are released as a new version; there is no guaranteed response time,
maintenance period or automatic update service.

Supported environment: Windows 11 x64 with Python 3.12 or 3.13. Windows Server
2022 and 2025 are covered by automated tests only. Detached ACPX monitoring is
recognized for exact ACPX versions 0.23.0 and 0.24.0; see
[compatibility limits](docs/detached-acpx.md).

## Reporting a vulnerability

Report vulnerabilities privately through GitHub:
[report a vulnerability](https://github.com/bassemzouari/AgentNotifier/security/advisories/new).
Do not open a public issue for a suspected vulnerability.

Include the AgentNotifier version, the affected component, a minimal
reproduction, and the expected and observed behavior. Redact diagnostic output.
Never include agent tokens, credentials, full hook payloads, conversation
transcripts, task databases, personal paths or unredacted backups.

## Security model

- AgentNotifier runs as the current user, needs no administrator rights and
  has no independent telemetry or cloud service. The task/event registry
  does not store prompt or response text. Optional agent processes retain
  their own provider traffic and history. The candidate's cooperative mode
  passes prompt data through private pipes and a temporary ACPX workspace;
  that workspace can contain provider-managed history and may remain after
  an interrupted supervisor. Protect it as private state.
- Native hook payloads are untrusted input. The observer never executes
  commands or grants permissions based on payload content. Child processes are
  started with explicit argument arrays.
- The wrapper grants no agent permissions. Each agent's own permission,
  sandbox and authentication settings stay in force. A Windows Job Object
  limits local process lifetime, not filesystem/network access or remote
  provider execution. The restricted cooperative candidate mode does not
  expose filesystem or terminal callbacks, but is not a security sandbox.
- Other processes running as the same Windows user are outside the trust
  boundary: they can already read and change the runtime and its database.
- Installation changes no agent configuration, registry keys or scheduled
  tasks. Those optional changes are separate, explicit operations with a
  read-only plan step and a documented way to reverse them.

## Release integrity

Each release publishes a SHA-256 checksum file next to the Windows ZIP. Compare
the digest before extracting the archive. A matching digest detects corruption;
it is not publisher authentication. Releases are not code-signed and carry no
publisher signature yet; see [release signatures](docs/release-signatures.md).

From a trusted clone, `scripts/verify_release_archive.py` checks an archive's
member inventory, hashes, version and source commit without extracting or
executing it.

## Maintainer process

Reproduce in isolated state, assess affected versions, add a regression test
and release a fixed version through the normal reviewed and tested workflow.
Never replace published release files in place, and never replay notification
deliveries or agent prompts as part of a fix. Publish an advisory once a fix
is available.
