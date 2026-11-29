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
contents. These checks are not code signing or publisher authentication. See
docs/public-readiness.md in the source checkout for remaining review gates.
