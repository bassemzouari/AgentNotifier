"""Exercise an optional detached checksum signature with disposable identities."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import verify_release_archive as v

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

            version = "0.7.0-rc.3"
            commit = "a"*40
            archive = root/("AgentNotifier-"+version+"-win-x64.zip")
            files = {name:b"fixture" for name in v.portable.FILES}
            files["pyproject.toml"] = b'[project]\nversion = "0.7.0rc3"\nlicense = "MIT"\nlicense-files = ["LICENSE", "NOTICE"]\n'
            manifest = {"format":2, "version":version, "commit":commit,
                        "platform":"windows-x64", "files":{
                            name:hashlib.sha256(data).hexdigest() for name,data in files.items()}}
            with zipfile.ZipFile(archive, "w") as bundle:
                for name,data in files.items():
                    bundle.writestr(name,data)
                bundle.writestr(v.portable.MANIFEST,json.dumps(manifest))
            archive_bytes = archive.read_bytes()
            entry = (hashlib.sha256(archive_bytes).hexdigest()+"  "+archive.name+"\n").encode()
            signature.unlink()
            sums.write_bytes(entry)
            self.assertEqual(run("-Y","sign","-f",root/"fixture","-n",NAMESPACE,sums).returncode,0)

            def verify_bundle(**overrides):
                args = dict(archive=archive, checksum_file=sums, signature=signature,
                            allowed_signers=trusted, ssh_keygen=SSH,
                            expected_version=version, expected_commit=commit)
                return v.verify_signed(**(args|overrides))

            report = verify_bundle()
            self.assertTrue(report["publisher_signature_verified"])
            self.assertFalse(report["executed_archive_content"])
            self.assertEqual(report["commit"],commit)
            cli = [sys.executable, str(Path(v.__file__).resolve()), str(archive),
                   "--signed-checksums",str(sums),"--signature",str(signature),
                   "--allowed-signers",str(trusted),"--ssh-keygen",SSH,
                   "--version",version,"--commit",commit]
            accepted = subprocess.run(cli,capture_output=True,timeout=20,cwd=root)
            self.assertEqual(accepted.returncode,0,accepted.stderr)
            self.assertTrue(json.loads(accepted.stdout)["publisher_signature_verified"])
            for invalid_cli in (cli[:-2], cli+["--sha256","0"*64]):
                self.assertNotEqual(subprocess.run(invalid_cli,capture_output=True,
                                                   timeout=20,cwd=root).returncode,0)
            for override in ({"allowed_signers":wrong}, {"expected_commit":"b"*40},
                             {"expected_version":"0.7.0-rc.2"},
                             {"ssh_keygen":"ssh-keygen"}, {"expected_commit":None}):
                with self.subTest(override=override), self.assertRaises(ValueError):
                    verify_bundle(**override)
            archive.write_bytes(archive_bytes+b"tampered")
            with self.assertRaises(ValueError):
                verify_bundle()
            archive.write_bytes(archive_bytes)
            for invalid in (entry+entry, entry.replace(b"  ",b" "), entry.replace(b"\n",b"\r\n"),
                            entry.replace(archive.name.encode(),b"../"+archive.name.encode()),
                            b"x"*(v.MAX_SIGNATURE_INPUT+1)):
                sums.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    verify_bundle()
            sums.write_bytes(entry)
            signature.write_bytes(b"invalid signature")
            with self.assertRaises(ValueError):
                verify_bundle()


if __name__ == "__main__":
    unittest.main()
