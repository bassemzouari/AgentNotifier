"""Verify a release ZIP without extracting or executing any member.

Obtain the expected digest independently from a trusted channel.
This is an integrity/provenance check, not publisher authentication.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import tomllib
import zipfile

import portable_install as portable

MAX_ARCHIVE = 16 * 1024 * 1024
MAX_MEMBER = 4 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024


def version_metadata(version):
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(?:-(rc|dev)\.(\d+))?", version)
    if not match:
        raise ValueError("Unsupported release version")
    base, kind, number = match.groups()
    return base if kind is None else base + (".dev" if kind == "dev" else "rc") + number


def unique_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs)


def verify(archive, expected_digest, expected_commit=None, source_repo=None):
    if not re.fullmatch(r"[0-9a-fA-F]{64}", expected_digest):
        raise ValueError("Expected trusted SHA-256 is required")
    if expected_commit is not None and not re.fullmatch(r"[0-9a-f]{40}", expected_commit):
        raise ValueError("Expected full source commit required")
    # Hash and inspect the same immutable byte sequence. Bound memory use.
    with Path(archive).open("rb") as stream:
        raw = stream.read(MAX_ARCHIVE + 1)
    if len(raw) > MAX_ARCHIVE:
        raise ValueError("Archive exceeds size limit")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != expected_digest.lower():
        raise ValueError("Archive digest mismatch")
    expected = set(portable.FILES) | {portable.MANIFEST}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries = z.infolist()
        names = [item.filename for item in entries]
        if len(names) != len(expected) or set(names) != expected:
            raise ValueError("Archive inventory mismatch")
        if sum(item.file_size for item in entries) > MAX_TOTAL:
            raise ValueError("Expanded archive exceeds size limit")
        for item in entries:
            mode = item.external_attr >> 16
            if (item.is_dir() or item.orig_filename != item.filename
                    or item.file_size > MAX_MEMBER or item.flag_bits & 1
                    or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                    or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                raise ValueError("Unsupported archive member type or size")
        manifest = unique_json(z.read(portable.MANIFEST))
        if (not isinstance(manifest, dict)
                or set(manifest) != {"format","version","commit","platform","files"}
                or type(manifest["format"]) is not int or manifest["format"] != 1
                or manifest["platform"] != "windows-x64"
                or not isinstance(manifest["commit"], str)
                or not re.fullmatch(r"[0-9a-f]{40}", manifest["commit"])):
            raise ValueError("Invalid manifest")
        version = manifest["version"]
        if not isinstance(version, str):
            raise ValueError("Invalid release version")
        normalized = version_metadata(version)
        if expected_commit is not None and manifest["commit"] != expected_commit:
            raise ValueError("Source commit mismatch")
        files = manifest["files"]
        if not isinstance(files, dict) or set(files) != set(portable.FILES):
            raise ValueError("Manifest inventory mismatch")
        for name in portable.FILES:
            content = z.read(name)
            if hashlib.sha256(content).hexdigest() != files[name]:
                raise ValueError("Payload hash mismatch: " + name)
            if source_repo is not None and name != "bin/agent-toast.exe":
                source = subprocess.check_output(
                    ["git","-C",str(source_repo),"show",manifest["commit"]+":"+name],
                    stderr=subprocess.DEVNULL, timeout=20)
                if content != source:
                    raise ValueError("Payload differs from source commit: " + name)
        metadata = tomllib.loads(z.read("pyproject.toml").decode("utf-8"))
        if metadata["project"]["version"] != normalized:
            raise ValueError("Project and distribution versions differ")
    return {"verified":True,"sha256":digest,"version":version,
            "commit":manifest["commit"],"members":len(entries),
            "source_files_compared":len(portable.FILES)-1 if source_repo is not None else 0,
            "executed_archive_content":False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--commit")
    parser.add_argument("--source-repo", type=Path)
    a = parser.parse_args()
    try:
        print(json.dumps(verify(a.archive,a.sha256,a.commit,a.source_repo)))
        return 0
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile,
            subprocess.SubprocessError, RuntimeError) as exc:
        print(json.dumps({"error":type(exc).__name__,"verification":False}),file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
