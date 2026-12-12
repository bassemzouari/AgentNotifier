"""Verifier tests use only synthetic archive bytes; no execution or extraction."""
import hashlib
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import verify_release_archive as v


class VerifyArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"fixture.zip"
        self.files={name:b"fixture" for name in v.portable.FILES}
        self.files["pyproject.toml"]=b'[project]\nversion = "0.7.0rc1"\nlicense = "MIT"\nlicense-files = ["LICENSE", "NOTICE"]\n'
        self.commit="a"*40
        self.manifest={"format":2,"version":"0.7.0-rc.1","commit":self.commit,
                       "platform":"windows-x64","files":{
                           n:hashlib.sha256(b).hexdigest() for n,b in self.files.items()}}
    def tearDown(self):
        self.tmp.cleanup()
    def build(self, extra=None, manifest_bytes=None, symlink=None):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(self.path,"w") as z:
                for name, data in self.files.items():
                    entry=zipfile.ZipInfo(name)
                    if name==symlink:
                        entry.create_system=3
                        entry.external_attr=(stat.S_IFLNK|0o777)<<16
                    z.writestr(entry,data)
                z.writestr(v.portable.MANIFEST,manifest_bytes if manifest_bytes is not None else json.dumps(self.manifest))
                if extra:
                    z.writestr(extra,b"unexpected")
        return hashlib.sha256(self.path.read_bytes()).hexdigest()
    def test_current_packager_cannot_select_legacy_distribution(self):
        import inspect
        import package_release as builder
        self.assertEqual(inspect.signature(builder.package).parameters["format_number"].default,3)
        with patch.object(builder,"git") as git_call:
            with self.assertRaisesRegex(ValueError,"requires distribution format 3"):
                builder.package("0.8.2-rc.1",self.path,format_number=2)
            git_call.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_valid_archive_without_executing(self):
        digest=self.build()
        with patch.object(v.subprocess,"check_output") as call:
            result=v.verify(self.path,digest,self.commit)
            call.assert_not_called()
        self.assertTrue(result["verified"])
        self.assertFalse(result["executed_archive_content"])
        self.assertEqual(result["members"],len(self.files)+1)
    def test_digest_checked_first(self):
        self.build()
        with patch.object(v.zipfile,"ZipFile") as z:
            with self.assertRaises(ValueError):
                v.verify(self.path,"0"*64)
            z.assert_not_called()
    def test_inventory_rejects_extra_traversal_and_duplicate(self):
        for name in ("../escape","bin/agent-notify.py","BIN/agent-notify.py"):
            with self.subTest(name=name),self.assertRaises(ValueError):
                v.verify(self.path,self.build(extra=name))
    def test_rejects_symlink(self):
        with self.assertRaises(ValueError):
            v.verify(self.path,self.build(symlink="README.md"))
    def test_payload_hash_mismatch(self):
        self.files["README.md"]=b"modified"
        with self.assertRaises(ValueError):
            v.verify(self.path,self.build())
    def test_duplicate_manifest_key(self):
        raw=json.dumps(self.manifest).replace('"format": 2','"format": 2, "format": 2')
        with self.assertRaises(ValueError):
            v.verify(self.path,self.build(manifest_bytes=raw))
    def test_version_and_source_identity(self):
        digest=self.build()
        with self.assertRaises(ValueError):
            v.verify(self.path,digest,"b"*40)
        self.manifest["version"]="0.8.0-rc.1"
        with self.assertRaises(ValueError):
            v.verify(self.path,self.build())
    def test_source_comparison_includes_every_nonbinary_member(self):
        def source(args,**kwargs):
            return self.files[args[-1].split(":",1)[1]]
        with patch.object(v.subprocess,"check_output",side_effect=source) as call:
            result=v.verify(self.path,self.build(),self.commit,Path("."))
        self.assertEqual(call.call_count,len(self.files)-1)
        self.assertEqual(result["source_files_compared"],len(self.files)-1)
        with patch.object(v.subprocess,"check_output",return_value=b"other"):
            with self.assertRaises(ValueError):
                v.verify(self.path,self.build(),self.commit,Path("."))
    def test_size_limits(self):
        digest=self.build()
        with patch.object(v,"MAX_ARCHIVE",10),self.assertRaises(ValueError):
            v.verify(self.path,digest)
        with patch.object(v,"MAX_MEMBER",1),self.assertRaises(ValueError):
            v.verify(self.path,digest)
    def test_previous_release_inventory_remains_supported(self):
        for name in v.portable.LEGAL_FILES:
            del self.files[name]
        self.files["pyproject.toml"]=b'[project]\nversion = "0.6.0rc1"\n'
        self.manifest.update(format=1,version="0.6.0-rc.1",
                             files={n:hashlib.sha256(b).hexdigest() for n,b in self.files.items()})
        self.assertTrue(v.verify(self.path,self.build())["verified"])
        self.manifest["version"]="0.7.0-rc.1"
        with self.assertRaises(ValueError):
            v.verify(self.path,self.build())

    def test_licensed_inventory_requires_both_legal_files(self):
        del self.files["NOTICE"]
        del self.manifest["files"]["NOTICE"]
        with self.assertRaises(ValueError):
            v.verify(self.path,self.build())

    def test_extended_inventory_and_legacy_format_are_distinct(self):
        for name in set(v.portable.BRIDGE_FILES)-set(v.portable.FILES):
            self.files[name]=b"bridge fixture"
        self.manifest["files"]={n:hashlib.sha256(b).hexdigest() for n,b in self.files.items()}
        with self.assertRaises(ValueError):
            v.verify(self.path,self.build())
        self.manifest["format"]=3
        self.assertTrue(v.verify(self.path,self.build())["verified"])
        del self.files["bin/agent_notify_acpx.mjs"]
        del self.manifest["files"]["bin/agent_notify_acpx.mjs"]
        with self.assertRaises(ValueError):
            v.verify(self.path,self.build())

    def test_version_normalization(self):
        self.assertEqual(v.version_metadata("1.0.0"),"1.0.0")
        self.assertEqual(v.version_metadata("0.7.0-dev.2"),"0.7.0.dev2")
        self.assertEqual(v.version_metadata("0.7.0-rc.2"),"0.7.0rc2")
        with self.assertRaises(ValueError):
            v.version_metadata("arbitrary")
