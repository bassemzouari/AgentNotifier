# Optional release signature contract

Private candidates currently use trusted expected SHA-256 and source/manifest
verification. These are not publisher authentication. No existing release is
signed or changed by this development work.

## Decision proposal

Use OpenSSH detached signatures over the exact SHA256SUMS file as an optional
low-dependency publisher-authentication mechanism. This is not Authenticode,
SmartScreen reputation, or a signed build attestation. On public GitHub
repositories, evaluate native Actions artifact attestations separately.
GitHub documents that private/internal repository attestations require
Enterprise Cloud:
https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations

A real dedicated publisher key, its protected custody, independently
distributed trusted public key, revocation/rotation and publication policy
require maintainer approval. Do not reuse SSH login keys, provision a real
key automatically, store a private key in Git or upload it to CI.
Do not trust an allowed-signers file solely because it accompanied the ZIP.

## Verification protocol

Use a separately trusted OpenSSH installation and an independently obtained
allowed-signers file containing a single approved publisher key. Use the
principal agentnotifier-publisher and namespace agentnotifier-release.
The approved key line takes this form (replace PUBLIC_KEY with the actual
trusted key type and base64 public key):

    agentnotifier-publisher namespaces="agentnotifier-release" PUBLIC_KEY

Signing is an explicit maintainer operation with an approved key path:

    ssh-keygen -Y sign -f APPROVED_KEY -n agentnotifier-release SHA256SUMS.txt

Verification must consume the exact checksum-file bytes on stdin. For
example, use Python subprocess.run with input=Path("SHA256SUMS.txt").read_bytes()
and the argument array below, rejecting a nonzero exit. Do not pipe through
PowerShell text processing, which may change bytes.

    ssh-keygen -Y verify -f TRUSTED_ALLOWED_SIGNERS -I agentnotifier-publisher -n agentnotifier-release -s SHA256SUMS.txt.sig

Only after signature verification, compare the expected SHA-256 for the
exact intended archive name, reject duplicate or unexpected checksum entries,
and run the standalone source/manifest verifier before extraction. Confirm
the intended version and commit independently: a valid signature on an older
release does not prevent rollback or establish freshness.

## Fixture acceptance

OpenSSH for Windows 9.5p2 successfully generated two disposable Ed25519
test identities in a temporary directory, signed synthetic checksum bytes,
verified the intended identity, rejected altered bytes, another trusted-key
file, a different principal and a different namespace. A mutated synthetic
artifact failed digest equality. The fixture removes its generated keys;
no actual publisher key is used. It verifies the primitive contract, not a
complete signed-distribution consumer, real key custody or public rollout.

## Integrated archive verifier

From an independently trusted source checkout, the optional strict mode is:

    python scripts/verify_release_archive.py ARCHIVE --signed-checksums SHA256SUMS.txt --signature SHA256SUMS.txt.sig --allowed-signers TRUSTED_ALLOWED_SIGNERS --ssh-keygen ABSOLUTE_TRUSTED_EXECUTABLE --version VERSION --commit FULL_COMMIT

The expected version and commit are mandatory, as is the absolute trusted
OpenSSH executable path. The checksum file must contain exactly one lowercase
SHA-256 entry, two spaces, the canonical AgentNotifier versioned Windows x64
ZIP filename and one LF. No alternate filenames or extra lines are accepted.
The verifier snapshots bounded checksum, signature and trusted signer inputs,
checks the signature over those exact bytes, then uses the existing bounded
archive verifier and checks the expected version. No extraction or execution
of archive members occurs. The unsigned --sha256 interface is unchanged;
signature errors never fall back to unsigned verification. Optional source
comparison remains available. This does not defend against compromise of the
trusted local executable, trust anchor or same-user environment, or guarantee
freshness without an independently selected version and commit.
