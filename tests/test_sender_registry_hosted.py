"""Real registry acceptance on disposable GitHub-hosted Windows runners only."""
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid
import winreg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import configure_toast_identity as sender
import portable_install as portable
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
            legal = root / "legal" / "0.0.1-dev.1"
            legal.mkdir(parents=True)
            for name in portable.LEGAL_FILES:
                shutil.copyfile(ROOT / name, legal / name)
            launch = subprocess.run(
                [sys.executable, "-B", str(root / "bin/agent-notify.py"), "run",
                 "--agent", "fixture", "--cwd", str(base), "--mute", "--headless",
                 "--", "-c", "pass"],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(launch.returncode, 0, launch.stderr)
            history = root / "notification-state" / "tasks.sqlite3"
            history_before = history.read_bytes()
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

                    # Test the combined registry/filesystem lifecycle. Hook and
                    # scheduler inventories are isolated: their separate acceptance
                    # tests do not authorize changes in this sender fixture.
                    before = {str(f.relative_to(root)): f.read_bytes()
                              for f in root.rglob("*") if f.is_file()}
                    with patch.object(portable, "_hook_inventory", return_value={"fixture": "absent"}), \
                         patch.object(portable, "_scheduler_inventory", return_value="no_literal_reference"):
                        with self.assertRaises(store.StoreError):
                            portable.archive_plan(root)
                        archive_plan = portable.archive_plan(root, receipt)
                        self.assertEqual(archive_plan["sender_fingerprint"], digest)
                        archived = portable.archive_installation(
                            root, archive_plan["generation"], archive_plan["fingerprint"],
                            True, receipt,
                        )
                        archive = Path(archived["archive"])
                        self.assertFalse(root.exists())
                        self.assertEqual({str(f.relative_to(archive)): f.read_bytes()
                                          for f in archive.rglob("*") if f.is_file()}, before)
                        self.assertEqual(sender.registry_values(), sender.retired_values(digest))
                        self.assertEqual(acl(), before_acl)
                        portable.restore_installation(
                            root, archive_plan["generation"], archive_plan["fingerprint"], True,
                        )
                        self.assertFalse(archive.exists())
                        self.assertEqual({str(f.relative_to(root)): f.read_bytes()
                                          for f in root.rglob("*") if f.is_file()}, before)
                    result = sender.change_retirement(root, "restore", digest, receipt, True)
                    self.assertEqual(result["mode"], "restored")
                    self.assertEqual(sender.registry_values(), owned)
                    self.assertEqual(acl(), before_acl)
                    self.assertFalse(sender.config_path(root).exists())
                    self.assertEqual(history.read_bytes(), history_before)
                    self.assertEqual(store.read_json(receipt)["fingerprint"], digest)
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
