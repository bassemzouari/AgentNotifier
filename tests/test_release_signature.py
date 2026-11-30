"""Exercise an optional detached checksum signature with disposable identities."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SSH = shutil.which("ssh-keygen")
NAMESPACE = "agentnotifier-release"
PRINCIPAL = "agentnotifier-publisher"


@unittest.skipUnless(SSH, "OpenSSH ssh-keygen required")
class ReleaseSignatureTest(unittest.TestCase):
    def test_detached_signature_contract(self):
        with tempfile.TemporaryDirectory(prefix="notifier-signature-") as directory:
            root = Path(directory)

            def run(*args, data=b""):
                return subprocess.run(
                    [SSH, *map(str, args)], input=data,
                    capture_output=True, timeout=20, cwd=root,
                )

            # Synthetic test identities only; never load a user's SSH key.
            for name in ("fixture", "other"):
                result = run("-q", "-t", "ed25519", "-N", "", "-f", root/name)
                self.assertEqual(result.returncode, 0, result.stderr)
            trusted = root/"allowed_signers"
            wrong = root/"other_signers"
            for target, key in ((trusted, "fixture"), (wrong, "other")):
                pub = (root/(key+".pub")).read_text(encoding="utf-8").split()
                target.write_text(
                    PRINCIPAL+' namespaces="'+NAMESPACE+'" '+ " ".join(pub[:2])+"\n",
                    encoding="utf-8",
                )
            artifact = b"synthetic AgentNotifier archive"
            checksum = (hashlib.sha256(artifact).hexdigest()+"  fixture.zip\n").encode()
            sums = root/"SHA256SUMS"
            sums.write_bytes(checksum)
            signed = run("-Y", "sign", "-f", root/"fixture", "-n", NAMESPACE, sums)
            self.assertEqual(signed.returncode, 0, signed.stderr)
            signature = root/"SHA256SUMS.sig"
            self.assertTrue(signature.is_file())

            def verify(data=checksum, *, signers=trusted, principal=PRINCIPAL,
                       namespace=NAMESPACE):
                return run("-Y", "verify", "-f", signers, "-I", principal,
                           "-n", namespace, "-s", signature, data=data)

            result = verify()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotEqual(verify(checksum+b"\n").returncode, 0)
            self.assertNotEqual(verify(signers=wrong).returncode, 0)
            self.assertNotEqual(verify(principal="untrusted").returncode, 0)
            self.assertNotEqual(verify(namespace="unrelated").returncode, 0)
            original_digest = checksum.split()[0].decode()
            self.assertNotEqual(hashlib.sha256(artifact+b"!").hexdigest(), original_digest)


if __name__ == "__main__":
    unittest.main()
