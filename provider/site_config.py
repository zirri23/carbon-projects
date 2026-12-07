"""Read the owner-selected, non-secret installation paths kept on the Mac's internal drive."""
import json
import os
import shutil
import sys
from pathlib import Path

SUPPORT = Path(os.environ.get("CARBON_PROJECTS_SUPPORT", Path.home() / "Library/Application Support/Carbon Projects"))
SITE_FILE = SUPPORT / "site.json"

def settings():
    if not SITE_FILE.exists():
        return {}
    if (SITE_FILE.resolve() != SITE_FILE or SITE_FILE.stat().st_uid != os.getuid()
            or SITE_FILE.stat().st_mode & 0o077):
        raise ValueError("Expected private owner-only Carbon Projects installation settings.")
    return json.loads(SITE_FILE.read_text())

def state_path():
    return Path(settings().get("root", SUPPORT / "Storage/CarbonProjects")) / "state"

def codex_cli():
    config = settings()
    candidates = [config.get("codex_cli"), os.environ.get("CARBON_PROJECTS_CODEX_CLI")]
    for app in ("ChatGPT", "Codex"):
        for root in (Path("/Applications"), Path.home() / "Applications"):
            resources = root / (app + ".app") / "Contents/Resources"
            candidates += [resources / "codex-cli/CodexCLI.app/Contents/MacOS/codex", resources / "codex"]
    for candidate in filter(None, candidates):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return Path(candidate).resolve()
    raise ValueError("Could not locate the Mac app's bundled Codex CLI. Pass --codex-cli at setup.")

def mounted(path, expected):
    """An absent removable drive must not fall through to a new directory on the startup disk."""
    mount = Path(expected)
    return mount.is_mount() and Path(path).is_relative_to(mount)

def volume_of(path):
    p = Path(path).resolve(strict=True)
    while not p.is_mount():
        if p == p.parent:
            raise ValueError("Cannot identify the selected filesystem.")
        p = p.parent
    return p

def runtime_python():
    return str(Path(settings().get("python", sys.executable)).absolute())

def required_program(name, discovered=None):
    candidates = [settings().get(name), discovered, shutil.which(name)]
    for candidate in filter(None, candidates):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(Path(candidate).absolute())
    raise ValueError("Missing executable: " + name)
