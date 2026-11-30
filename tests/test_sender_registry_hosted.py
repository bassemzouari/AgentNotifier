"""Real registry acceptance on disposable GitHub-hosted Windows runners only."""
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid
import winreg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import configure_toast_identity as sender
import runtime_manager as manager
import runtime_store as store

HOSTED = (
    os.environ.get("GITHUB_ACTIONS") == "true"
    and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    and os.environ.get("AGENT_NOTIFIER_HOSTED_REGISTRY_TEST") == "1"
)


if os.environ.get("AGENT_NOTIFIER_HOSTED_REGISTRY_TEST") == "1" and not HOSTED:
    raise RuntimeError("Registry acceptance requires a GitHub-hosted runner")


@unittest.skipUnless(HOSTED, "Requires explicit disposable hosted-runner acceptance")
class HostedSenderRegistryTests(unittest.TestCase):
    def test_real_retirement_restore_and_acl_preservation(self):
        identity = "AgentNotifier.CI." + uuid.uuid4().hex
        key_path = sender.KEY + "\\" + identity
        production = sender.registry_values()

        def acl():
            # Read the native self-relative owner/group/DACL descriptor from
            # the same HKCU view as the mutation, without a provider subprocess.
            get_security = C.WinDLL("advapi32").RegGetKeySecurity
            get_security.argtypes = [
                W.HKEY, W.DWORD, C.c_void_p, C.POINTER(W.DWORD),
            ]
            get_security.restype = W.LONG
            owner_group_dacl = 0x7
            read_control = 0x20000
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0,
                                read_control) as key:
                size = W.DWORD()
                status = get_security(int(key), owner_group_dacl, None, C.byref(size))
                if status != 122:  # ERROR_INSUFFICIENT_BUFFER
                    raise C.WinError(status)
                descriptor = C.create_string_buffer(size.value)
                status = get_security(int(key), owner_group_dacl, descriptor, C.byref(size))
                if status:
                    raise C.WinError(status)
                return descriptor.raw[:size.value]

        with tempfile.TemporaryDirectory(prefix="notifier-hosted-") as directory:
            base = Path(directory)
            root = base / "runtime"
            receipt = base / "receipt.json"
            manager.initialize(root)
            manager.stage(root, "0.0.1-dev.1")
            manager.activate(root, "0.0.1-dev.1", 0)
            history = root / "notification-state" / "fixture-history.bin"
            history.write_bytes(b"synthetic history")
            with patch.object(sender, "IDENTITY", identity):
                self.assertIsNone(sender.registry_values())
                try:
                    sender.register_new(root)
                    owned = sender.expected_values(root)
                    self.assertEqual(sender.registry_values(), owned)
                    before_acl = acl()
                    self.assertTrue(before_acl)
                    plan = sender.retirement_plan(root)
                    self.assertTrue(plan["can_retire"])
                    digest = plan["fingerprint"]

                    # Real conflicting registry inventory must fail closed.
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0,
                                        winreg.KEY_SET_VALUE) as key:
                        winreg.SetValueEx(key, "FixtureConflict", 0, winreg.REG_SZ, "keep")
                    with self.assertRaises(store.StoreError):
                        sender.change_retirement(root, "retire", digest, receipt, True)
                    self.assertFalse(receipt.exists())
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0,
                                        winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
                        self.assertEqual(winreg.QueryValueEx(key, "FixtureConflict")[0], "keep")
                        winreg.DeleteValue(key, "FixtureConflict")

                    result = sender.change_retirement(root, "retire", digest, receipt, True)
                    self.assertEqual(result["mode"], "retired")
                    self.assertEqual(sender.registry_values(), sender.retired_values(digest))
                    self.assertEqual(acl(), before_acl)
                    self.assertTrue(sender.retirement_plan(root)["can_restore_from_receipt"])
                    self.assertEqual(store.read_json(receipt)["fingerprint"], digest)
                    self.assertFalse(sender.config_path(root).exists())

                    result = sender.change_retirement(root, "restore", digest, receipt, True)
                    self.assertEqual(result["mode"], "restored")
                    self.assertEqual(sender.registry_values(), owned)
                    self.assertEqual(acl(), before_acl)
                    self.assertFalse(sender.config_path(root).exists())
                    self.assertEqual(history.read_bytes(), b"synthetic history")
                    self.assertEqual(store.pointer(root)["generation"], 1)
                finally:
                    # Only the unique test-owned leaf; never the production sender.
                    try:
                        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key_path)
                    except FileNotFoundError:
                        pass
                    self.assertIsNone(sender.registry_values())
            self.assertEqual(sender.registry_values(), production)


if __name__ == "__main__":
    unittest.main()
