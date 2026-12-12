"""Build a distribution from a clean Git commit, not the live installation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import zipfile

import portable_install as portable
import runtime_store as store
import verify_release_archive as verifier

ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], timeout=30)


def package(version, output, format_number=3):
    version = store.version_name(version)
    if type(format_number) is not int or format_number != 3:
        raise store.StoreError("Current source requires distribution format 3")
    names = portable.archive_inventory(format_number, version)
    output = store.safe(output)
    if output.exists():
        raise store.StoreError("Distribution already exists; no overwrite")
    if not output.parent.is_dir():
        raise store.StoreError("Output parent must exist")
    if git("status", "--porcelain", "--untracked-files=all").strip():
        raise store.StoreError("Package a clean committed checkout")
    commit = git("rev-parse", "HEAD").decode().strip()
    metadata = tomllib.loads(git("show", commit + ":pyproject.toml").decode("utf-8"))
    if metadata["project"]["version"] != verifier.version_metadata(version):
        raise store.StoreError("Release version differs from committed project metadata")
    with tempfile.TemporaryDirectory(prefix="agent-notifier-package-") as directory:
        source = Path(directory) / "bundle"
        source.mkdir()
        for name in names:
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if name != "bin/agent-toast.exe":
                path.write_bytes(git("show", commit + ":" + name))
        subprocess.run([sys.executable, str(source / "scripts/build_toast.py")],
                       cwd=source, check=True, timeout=60)
        metadata = {"format": format_number, "version": version, "commit": commit,
                    "platform": "windows-x64",
                    "files": {name: store.hash_file(source / name) for name in names}}
        store.atomic_json(source / portable.MANIFEST, metadata)
        portable.verify_bundle(source)
        portable.dependencies(source)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".bundle-", delete=False) as stream:
                temp = Path(stream.name)
            with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name in sorted((*names, portable.MANIFEST)):
                    entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                    entry.compress_type = zipfile.ZIP_DEFLATED
                    archive.writestr(entry, (source / name).read_bytes())
            digest = store.hash_file(temp)
            verifier.verify(temp, digest, commit, ROOT)
            os.rename(temp, output)
        finally:
            if temp is not None and temp.exists():
                temp.unlink()
    return {"archive": str(output), "sha256": digest, "version": version,
            "commit": commit, "files": len(names) + 1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--format",type=int,choices=(3,),default=3)
    a = parser.parse_args()
    try:
        print(json.dumps(package(a.version, a.output, a.format)))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, store.StoreError)
                          else type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
