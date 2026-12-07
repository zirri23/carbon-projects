#!/usr/bin/env python3
"""Build a local native macOS chooser and checksum-addressed installation bundle."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
MINIMUM = "14.0"
APP_ID = "io.github.zirri23.carbonprojects"

def build(output, companion=False):
    if sys.platform != "darwin" or sys.version_info < (3, 11):
        raise SystemExit("Build on macOS with Python 3.11 or later.")
    output = output.absolute()
    if output.exists():
        raise SystemExit("Choose a new output directory.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".carbon-build.") as work:
        folder = Path(work) / "package"
        folder.mkdir()
        for name in ("host", "provider"):
            shutil.copytree(ROOT / name, folder / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(ROOT / "provider/site_config.py", folder / "host/site_config.py")
        for name in ("install.py", "verify.py", "README.md", "LICENSE"):
            shutil.copy2(ROOT / name, folder / name)
        if companion:
            content = folder / "Carbon Projects.app/Contents"
            (content / "MacOS").mkdir(parents=True)
            (content / "Resources").mkdir()
            shutil.copytree(folder / "host", content / "Resources/host")
            binary = content / "MacOS/CarbonProjects"
            env = {**os.environ, "MACOSX_DEPLOYMENT_TARGET": MINIMUM}
            target = f"{platform.machine()}-apple-macos{MINIMUM}"
            subprocess.run(["/usr/bin/xcrun","swiftc","-O","-parse-as-library","-target",target,
                "-module-cache-path",str(Path(work)/"modules"),str(ROOT/"mac/CarbonProjects.swift"),
                "-o",str(binary)], env=env, check=True)
            info = {"CFBundleIdentifier": APP_ID, "CFBundleURLTypes": [{"CFBundleURLName":"Carbon Projects",
                "CFBundleURLSchemes":["carbonprojects"]}], "CFBundleName":"Carbon Projects","CFBundleDisplayName":"Carbon Projects",
                "CFBundleExecutable":"CarbonProjects","CFBundlePackageType":"APPL","CFBundleVersion":"1",
                "CFBundleShortVersionString":"1.0",
                "NSRemovableVolumesUsageDescription":"Carbon Projects uses your chosen local development volume for project storage and working files.",
                "NSDocumentsFolderUsageDescription":"Carbon Projects reads saved Codex project locations you keep in Documents.",
                "NSDesktopFolderUsageDescription":"Carbon Projects reads saved Codex project locations you keep on the Desktop.","LSMinimumSystemVersion":MINIMUM,"NSHighResolutionCapable":True}
            (content/"Info.plist").write_bytes(plistlib.dumps(info))
            app=content.parent
            subprocess.run(["/usr/bin/codesign","--force","--sign","-","--identifier",APP_ID,str(app)],check=True)
            subprocess.run(["/usr/bin/codesign","--verify","--deep","--strict",str(app)],check=True)
            report=subprocess.check_output(["/usr/bin/xcrun","vtool","-show-build",str(binary)],text=True)
            if not any(line.split()==["minos", MINIMUM] for line in report.splitlines()):
                raise RuntimeError("The linked binary does not match the macOS deployment target.")
        files = {str(p.relative_to(folder)):hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in sorted(folder.rglob("*")) if p.is_file()}
        release = hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()[:24]
        (folder/"manifest.json").write_text(json.dumps({"release":release,"files":files},indent=2)+"\n")
        folder.rename(output)
        print(f"Built {output} ({release}, macOS {MINIMUM}+, {platform.machine()})")

if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=ROOT/".build/release")
    parser.add_argument("--companion", action="store_true", help="Also build the optional Swift Finder companion.")
    args=parser.parse_args()
    build(args.output, args.companion)
