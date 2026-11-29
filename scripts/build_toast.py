"""Build the Windows WinRT helper using the installed .NET Framework compiler."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

def main():
    if os.name != "nt":
        raise SystemExit("The WinRT helper requires Windows.")
    windows = Path(os.environ["SystemRoot"])
    framework = windows / "Microsoft.NET/Framework64/v4.0.30319"
    metadata = windows / "System32/WinMetadata"
    compiler = framework / "csc.exe"
    refs = [
        framework / "System.Runtime.dll",
        framework / "System.Runtime.WindowsRuntime.dll",
        framework / "System.Runtime.InteropServices.WindowsRuntime.dll",
        metadata / "Windows.Foundation.winmd",
        metadata / "Windows.Data.winmd",
        metadata / "Windows.UI.winmd",
    ]
    for path in [compiler, *refs]:
        if not path.is_file():
            raise SystemExit(f"Required Windows component missing: {path.name}")
    output = ROOT / "bin/agent-toast.exe"
    subprocess.run([str(compiler), "/nologo", "/target:exe", f"/out:{output}",
                    *[f"/reference:{p}" for p in refs],
                    str(ROOT / "platforms/windows/agent-toast.cs")], check=True)
    print(f"Built {output.name}")

if __name__ == "__main__":
    main()
