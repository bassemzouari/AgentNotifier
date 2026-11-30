"""Isolated Windows executable lookup tests; never execute candidate files."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT=Path(__file__).resolve().parents[1]/"bin/agent-notify.py"
sys.path.insert(0,str(SCRIPT.parent))
spec=importlib.util.spec_from_file_location("discovery_fixture",SCRIPT)
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class ExecutableDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="notifier-discovery-")
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.primary=self.root/"process path"
        self.fallback=self.root/"configured path"
        self.primary.mkdir();self.fallback.mkdir()

    def candidate(self,directory,name="acpx.cmd"):
        p=directory/name;p.write_text("fixture, not executable")
        return str(p.resolve())

    def test_process_path_wins_without_registry_lookup(self):
        first=self.candidate(self.primary)
        self.candidate(self.fallback)
        with patch.dict(os.environ,{"PATH":str(self.primary)}), \
             patch.object(m,"configured_windows_paths") as configured:
            self.assertEqual(m.resolve_executable("acpx.cmd"),(first,"process_path"))
            configured.assert_not_called()

    def test_missing_inherited_path_falls_back_without_mutation(self):
        expected=self.candidate(self.fallback)
        with patch.dict(os.environ,{"PATH":str(self.primary)}), \
             patch.object(m,"configured_windows_paths",return_value=[str(self.fallback)]):
            before=dict(os.environ)
            self.assertEqual(m.resolve_executable("acpx.cmd"),(expected,"configured_path"))
            self.assertEqual(dict(os.environ),before)

    def test_no_implicit_current_directory_or_relative_entries(self):
        self.candidate(self.root)
        old=Path.cwd()
        try:
            os.chdir(self.root)
            with patch.dict(os.environ,{"PATH":";.;relative;C:relative"}), \
                 patch.object(m,"configured_windows_paths",return_value=[".",str(self.primary)]):
                with self.assertRaises(FileNotFoundError):m.exe("acpx.cmd")
                self.assertEqual(m.executable_status("acpx.cmd"),"missing")
        finally:os.chdir(old)

    def test_quoted_absolute_entry_and_exact_filename(self):
        expected=self.candidate(self.primary,"node.exe")
        with patch.dict(os.environ,{"PATH":'"'+str(self.primary)+'"'}), \
             patch.object(m,"configured_windows_paths",return_value=[]):
            self.assertEqual(m.exe("node.exe"),expected)
            with self.assertRaises(ValueError):m.exe("node")
            with self.assertRaises(ValueError):m.exe("../node.exe")

    def test_missing_registry_keys_are_not_fatal(self):
        with patch("winreg.OpenKey",side_effect=PermissionError), \
             patch.dict(os.environ,{"PATH":str(self.primary)}):
            self.assertEqual(m.executable_status("acpx.cmd"),"missing")

    def test_machine_then_user_and_duplicate_paths(self):
        expected=self.candidate(self.fallback)
        with patch.dict(os.environ,{"PATH":str(self.primary)}), \
             patch.object(m,"configured_windows_paths",return_value=[str(self.primary),str(self.fallback)]):
            self.assertEqual(m.exe("acpx.cmd"),expected)
