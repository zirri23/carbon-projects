#!/usr/bin/env python3
"""Exercise the real Mac lifecycle without a model call or a change to the signed-in profile.

Run on a logged-in macOS desktop with Python 3.11+ and a Codex app-server executable.
Default mode builds and installs headlessly. Use --companion to also check explicit and
late GUI installation, or --package to test an already-built default package.
The installer receipt and LaunchAgent plist live in a temporary directory. The test
loads one uniquely labeled service and later unloads it. On removable storage, a new
launch agent must be able to read the chosen directory under macOS privacy settings.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import queue
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from urllib.parse import urlsplit
import uuid


STANDARD = "openai"
STANDARD_MODEL = "gpt-6.2-astra"
CARBON = "carbon_mac"
CARBON_MODEL = "gemini-4-carbon-high"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(argv, env, *, timeout=90, cwd=None, checked=True):
    p = subprocess.run(
        [str(a) for a in argv],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        text=True,
    )
    if checked and p.returncode:
        detail = (p.stderr or p.stdout).strip().splitlines()
        # The fixture process has no real credentials. Avoid serializing registration/config objects in failures.
        last = detail[-1][:220] if detail else "no diagnostic"
        if any(
            k in last.lower() for k in ("x-carbon-local", "bearer", "credentials", "http_headers")
        ):
            last = "diagnostic contained a credential field"
        raise RuntimeError(f"{Path(argv[0]).name} exited {p.returncode}: {last}")
    return p


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def live_fingerprint():
    """Read only settings that a misplaced install could overwrite. Ignore live chat databases."""
    home = Path.home()
    cfg = Path(os.environ.get("CODEX_HOME", home / ".codex"))
    support = Path(
        os.environ.get(
            "CARBON_PROJECTS_SUPPORT", home / "Library/Application Support/Carbon Projects"
        )
    )
    locations = {
        cfg / "config.toml",
        home / "Applications/Carbon Projects.app/Contents/Info.plist",
        home / "Applications/Carbon Projects.app/Contents/MacOS/CarbonProjects",
    }
    if support.is_dir():
        locations.update(p for p in support.glob("*.json") if p.is_file())
        locations.update(p for p in (support / "service").glob("*.py") if p.is_file())
    agents = home / "Library/LaunchAgents"
    if agents.is_dir():
        locations.update(p for p in agents.glob("*.plist") if "carbon" in p.name.lower())
    return {str(p): sha(p) if p.is_file() else None for p in locations}


def find_native(arg):
    paths = (
        [Path(arg)]
        if arg
        else [
            Path(
                "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
            ),
            Path("/Applications/Codex.app/Contents/Resources/codex"),
            Path(shutil.which("codex") or "/nonexistent/codex"),
        ]
    )
    for p in paths:
        if p.is_file() and os.access(p, os.X_OK):
            return p.resolve()
    raise RuntimeError("Pass the path to a Codex CLI executable with --codex-cli")


@contextmanager
def native_client(cli, env, cwd):
    p = subprocess.Popen(
        [str(cli), "app-server", "--listen", "stdio://"],
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    incoming = queue.Queue()
    serial = 0

    def consume():
        for line in p.stdout:
            try:
                incoming.put(json.loads(line))
            except ValueError:
                continue
        incoming.put(None)

    threading.Thread(target=consume, daemon=True).start()

    def send(obj):
        p.stdin.write(json.dumps(obj) + "\n")
        p.stdin.flush()

    def call(method, params):
        nonlocal serial
        # This client deliberately offers no turn/start, send or model endpoint.
        if method not in {
            "initialize",
            "project/create",
            "config/read",
            "thread/start",
            "thread/read",
        }:
            raise AssertionError("Unknown verification RPC")
        serial += 1
        rid = serial
        send({"id": rid, "method": method, "params": params})
        end = time.monotonic() + 30
        while time.monotonic() < end:
            try:
                msg = incoming.get(timeout=max(0.02, end - time.monotonic()))
            except queue.Empty:
                break
            if msg is None:
                raise RuntimeError("Native app-server closed its pipe")
            if "id" in msg and "method" in msg:
                send(
                    {
                        "id": msg["id"],
                        "error": {
                            "code": -32601,
                            "message": "No tools or inference in lifecycle fixture",
                        },
                    }
                )
                continue
            if msg.get("id") == rid:
                if "error" in msg:
                    raise RuntimeError(f"Native {method} failed: {msg['error'].get('code')}")
                return msg["result"]
        raise TimeoutError(method)

    try:
        call(
            "initialize",
            {
                "clientInfo": {"name": "portable_lifecycle_check", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        send({"method": "initialized", "params": {}})
        yield call
    finally:
        p.terminate()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        p.stdin.close()
        p.stdout.close()


def fixture(tmp):
    home = tmp / "Disposable Home"
    cfg = home / "Codex Settings"
    db = tmp / "Native DB"
    support = home / "Fixture App Support"
    storage = tmp / "Development Storage"
    scratch = tmp / "Private Scratch"
    project = tmp / "Camera Fixture"
    temporary = tmp / "Temporary Files"
    for p in (home, cfg, db, support, storage, scratch, project, temporary):
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
    userpath = os.pathsep.join(
        dict.fromkeys(
            [
                str(Path(sys.executable).resolve().parent),
                "/opt/homebrew/bin",
                "/usr/local/bin",
                "/usr/bin",
                "/bin",
                "/usr/sbin",
                "/sbin",
            ]
        )
    )
    proxy = "http://127.0.0.1:9"
    env = {
        "HOME": str(home),
        "PATH": userpath,
        "LANG": "en_US.UTF-8",
        "TMPDIR": str(temporary),
        "CODEX_HOME": str(cfg),
        "CODEX_SQLITE_HOME": str(db),
        "CARBON_PROJECTS_SUPPORT": str(support),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        **{
            k: proxy
            for k in (
                "http_proxy",
                "https_proxy",
                "all_proxy",
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
            )
        },
    }
    # Ordinary independent settings deliberately retained after install and complete rollback.
    (cfg / "config.toml").write_text(
        f'model={json.dumps(STANDARD_MODEL)}\nmodel_provider="openai"\nmodel_reasoning_effort="low"\ncli_auth_credentials_store="file"\n[projects.{json.dumps(str(project))}]\ntrust_level="trusted"\n'
    )
    (project / "camera.py").write_text("CAMERA_LIMIT = 4\n")
    agy = tmp / "Fake Agy"
    canary = tmp / "model-called"
    agy.write_text(
        '#!/bin/sh\ncase "$1" in\n--version|version) echo "fixture-only agy"; exit 0;;\nesac\nprintf "%s\\n" invoked > '
        + "'"
        + str(canary).replace("'", "'\\''")
        + "'"
        + "\nexit 90\n"
    )
    agy.chmod(0o700)
    return env, cfg, db, support, storage, scratch, project, agy, canary


def native_project(cli, env, cfg, db, project):
    with native_client(cli, env, project) as call:
        result = call(
            "project/create",
            {
                "name": "Portable lifecycle fixture",
                "roots": [{"path": str(project)}],
                "idempotencyKey": str(uuid.uuid4()),
            },
        )
        pid = result["project"]["id"]
    require((db / "state_5.sqlite").is_file(), "Native fixture database was not created")
    # Desktop owns a separate saved-roots index. Initialize only this disposable copy.
    with sqlite3.connect(cfg / ".codex-global-state.sqlite") as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS settings(scope TEXT NOT NULL,key TEXT NOT NULL,value TEXT,PRIMARY KEY(scope,key))"
        )
        c.execute(
            "INSERT OR REPLACE INTO settings VALUES(?,?,?)",
            (
                "global",
                "local-projects",
                json.dumps(
                    {pid: {"name": "Portable lifecycle fixture", "rootPaths": [str(project)]}}
                ),
            ),
        )
    return pid


def effective(cli, env, project, expect_provider, expect_model, registered):
    with native_client(cli, env, project) as call:
        value = call("config/read", {"includeLayers": False})["config"]
        providers = value.get("model_providers") or {}
        tools = value.get("mcp_servers") or {}
        require(
            (CARBON in providers) == registered and ("carbon_workspace" in tools) == registered,
            "Unexpected native provider or tool registration",
        )
        if registered:
            provider = providers[CARBON]
            address = urlsplit(provider["base_url"])
            require(
                address.scheme == "http"
                and address.hostname == "127.0.0.1"
                and address.path.rstrip("/") == "/v1"
                and bool(address.port),
                "Provider is not a private loopback Responses route",
            )
            require(
                provider.get("requires_openai_auth") is False
                and set((provider.get("http_headers") or {})) == {"X-Carbon-Local"},
                "Scoped local provider authentication is missing",
            )
            require(
                set(tools["carbon_workspace"]["enabled_tools"])
                == {"review_changes", "apply_and_test"},
                "Unexpected enabled native tools",
            )
        require(
            value.get("model_provider") == expect_provider and value.get("model") == expect_model,
            "Effective native defaults do not match the lifecycle state",
        )
        session = call(
            "thread/start",
            {
                "cwd": str(project),
                "runtimeWorkspaceRoots": [str(project)],
                "ephemeral": True,
                "approvalPolicy": "never",
                "sandbox": "read-only",
                "allowProviderModelFallback": False,
            },
        )
        require(
            (session.get("modelProvider"), session.get("model")) == (expect_provider, expect_model),
            "A newly initialized native chat used different defaults",
        )
        require(
            session["thread"].get("ephemeral") is True,
            "Native metadata check created durable user history",
        )


NO_GUI_PROGRAMS = """import os, runpy, sys
script = sys.argv.pop(1)
sys.argv[0] = script
forbidden = {"swift", "swiftc", "xcrun", "xcodebuild", "codesign", "lsregister", "open", "osascript"}
def audit(event, args):
    if event == "subprocess.Popen" and os.path.basename(os.fsdecode(args[0])) in forbidden:
        raise RuntimeError("Headless path invoked optional GUI tooling: " + os.fsdecode(args[0]))
sys.addaudithook(audit)
runpy.run_path(script, run_name="__main__")
"""


def python_command(script, *, headless):
    command = [sys.executable, "-B"]
    return [*command, "-c", NO_GUI_PROGRAMS, script] if headless else [*command, script]


def app_contents(path):
    if not path.exists():
        return None
    return {str(p.relative_to(path)): sha(p) for p in path.rglob("*") if p.is_file()}


def lifecycle(package, cli, tmp, mode="headless", companion_package=None):
    env, cfg, db, support, storage, scratch, project, agy, canary = fixture(tmp)
    label = "org.carbonprojects.fixture." + uuid.uuid4().hex
    gui = f"gui/{os.getuid()}"
    service = f"{gui}/{label}"
    launch = "/bin/launchctl"
    require(
        run([launch, "print", gui], env, checked=False).returncode == 0,
        "A logged-in macOS GUI launchd session is required",
    )

    def loaded():
        return run([launch, "print", service], env, checked=False).returncode == 0

    require(not loaded(), "A launchd job already uses the unique fixture label")
    original = tomllib.loads((cfg / "config.toml").read_text())
    source_before = sha(project / "camera.py")
    native_project(cli, env, cfg, db, project)
    effective(cli, env, project, STANDARD, STANDARD_MODEL, False)
    plist = Path(env["HOME"]) / "Library/LaunchAgents" / (label + ".plist")
    installed_app = Path(env["HOME"]) / "Applications/Carbon Projects.app"
    if mode == "headless":
        # This fixture belongs to a previous user installation. No headless stage owns it.
        contents = installed_app / "Contents"
        contents.mkdir(parents=True)
        (contents / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": "org.example.preexisting"})
        )
    prior_app = app_contents(installed_app)
    install = python_command(package / "install.py", headless=mode != "explicit")
    verify = [sys.executable, "-B", package / "verify.py"]

    def check_verify(expect):
        out = run(verify, env, cwd=package).stdout
        try:
            result = json.loads(out)
        except ValueError:
            raise RuntimeError("The verification command did not return JSON")
        require(
            result["effective_provider"] == expect
            and result["saved_local_projects"] == 1
            and result["native_project_matches"] == 1,
            "The verification command did not find the isolated project/provider",
        )

    required_flags = (
        "--storage",
        "--scratch",
        "--codex-home",
        "--sqlite-home",
        "--codex-cli",
        "--agy",
        "--label",
    )
    help_text = run([*install, "install", "--help"], env, cwd=package).stdout
    require(
        all(flag in help_text for flag in required_flags),
        "This release does not expose an isolated installer",
    )
    try:
        run(
            [
                *install,
                "install",
                *(["--companion"] if mode == "explicit" else []),
                "--storage",
                storage,
                "--scratch",
                scratch,
                "--codex-home",
                cfg,
                "--sqlite-home",
                db,
                "--codex-cli",
                cli,
                "--agy",
                agy,
                "--label",
                label,
            ],
            env,
            cwd=package,
        )
        expected_app = (
            app_contents(package / "Carbon Projects.app") if mode == "explicit" else prior_app
        )
        require(
            app_contents(installed_app) == expected_app
            and (mode != "explicit" or bool(expected_app)),
            "Initial install did not honor the requested companion ownership",
        )
        require(loaded() and plist.is_file(), "Real launchd did not load the test service")
        definition = plistlib.loads(plist.read_bytes())
        require(definition["Label"] == label, "Install registered the wrong label")
        require(
            all(
                str(path) in definition["ProgramArguments"]
                for path in (support / "service/launch_guard.py", storage / "CarbonProjects/state")
            )
            and (
                definition["WorkingDirectory"] == "/"
                or Path(definition["WorkingDirectory"]).is_relative_to(tmp)
            )
            and definition["EnvironmentVariables"].get("CARBON_PROJECTS_SUPPORT") == str(support)
            and definition["EnvironmentVariables"].get("HOME") == env["HOME"],
            "Launchd did not select the isolated service, storage, home, and support settings",
        )
        check_verify(STANDARD)
        effective(cli, env, project, STANDARD, STANDARD_MODEL, True)
        run([*install, "enable"], env, cwd=package)
        check_verify(CARBON)
        effective(cli, env, project, CARBON, CARBON_MODEL, True)
        run([*install, "restore"], env, cwd=package)
        check_verify(STANDARD)
        effective(cli, env, project, STANDARD, STANDARD_MODEL, True)
        require(
            loaded(), "Restoring the ordinary default prematurely unloaded the optional service"
        )
        require(
            app_contents(installed_app) == expected_app,
            "Selecting and restoring a model changed the companion",
        )
        if mode == "later":
            require(not installed_app.exists(), "Headless install unexpectedly created a companion")
            add_on = python_command(companion_package / "install.py", headless=False)
            run([*add_on, "companion"], env, cwd=companion_package)
            built_app = app_contents(companion_package / "Carbon Projects.app")
            require(
                bool(built_app) and app_contents(installed_app) == built_app,
                "Adding the companion later did not install the matching built app",
            )
            effective(cli, env, project, STANDARD, STANDARD_MODEL, True)
        if mode in {"later", "explicit"}:
            run(["/usr/bin/codesign", "--verify", "--deep", "--strict", installed_app], env)
        # A headless install that later added an owned companion now has an app to deregister.
        disable = python_command(package / "install.py", headless=mode == "headless")
        run([*disable, "disable"], env, cwd=package)
        require(
            app_contents(installed_app) == prior_app,
            "Disable removed an unowned app or left the owned companion installed",
        )
        effective(cli, env, project, STANDARD, STANDARD_MODEL, False)
        require(
            not loaded() and not plist.exists(),
            "The isolated launchd service or plist survived disable",
        )
        require(
            tomllib.loads((cfg / "config.toml").read_text()) == original,
            "Original and unrelated user settings were not restored",
        )
        require(sha(project / "camera.py") == source_before, "The fixture project changed")
        require(not canary.exists(), "The AGY inference canary was invoked")
    except RuntimeError as exc:
        if "reserved socket" in str(exc):
            raise RuntimeError(
                "The isolated launch agent did not finish starting. On a removable volume, "
                "check macOS Privacy & Security for your chosen Python runtime and inspect "
                "the launchd diagnostic. Run the smoke from storage already authorized for "
                "that process. The installer did not acknowledge the reserved socket."
            ) from exc
        raise
    finally:
        if loaded():
            run([launch, "bootout", service], env, checked=False)
        require(not loaded(), "Failed to remove the disposable test service")


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--package", type=Path, help="Use an already-built release directory")
    args.add_argument(
        "--companion",
        action="store_true",
        help="Also exercise explicit and late companion installation",
    )
    args.add_argument(
        "--companion-package", type=Path, help="Prebuilt optional companion release for --companion"
    )
    args.add_argument(
        "--repo",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Source checkout containing build.py",
    )
    args.add_argument(
        "--scratch-parent",
        type=Path,
        help="Existing private scratch parent (default: system temporary directory)",
    )
    args.add_argument("--codex-cli", help="Path to the official native Codex binary")
    opts = args.parse_args()
    if platform.system() != "Darwin" or sys.version_info < (3, 11):
        raise SystemExit("Requires macOS and Python 3.11 or later")
    cli = find_native(opts.codex_cli)
    before = live_fingerprint()
    try:
        with tempfile.TemporaryDirectory(
            prefix="carbon-install-smoke-", dir=opts.scratch_parent
        ) as dirname:
            tmp = Path(dirname).resolve(strict=True)
            env, *_ = fixture(tmp / "Build Sandbox")

            def build(name, companion):
                target = tmp / name
                builder = python_command(opts.repo.resolve() / "build.py", headless=not companion)
                run(
                    [*builder, "--output", target, *(["--companion"] if companion else [])],
                    env,
                    timeout=240,
                    cwd=opts.repo,
                )
                require(
                    (target / "Carbon Projects.app").is_dir() == companion,
                    "Build did not honor the requested packaging mode",
                )
                return target

            package = (
                opts.package.resolve(strict=True)
                if opts.package
                else build("Headless Release", False)
            )
            require(
                (package / "install.py").is_file() and (package / "verify.py").is_file(),
                "The test needs a built release directory",
            )
            reports = {
                "default_release": json.loads((package / "manifest.json").read_text())["release"]
            }
            if opts.companion:
                optional = (
                    opts.companion_package.resolve(strict=True)
                    if opts.companion_package
                    else build("Companion Release", True)
                )
                require(
                    (optional / "Carbon Projects.app").is_dir(),
                    "--companion requires a release containing the optional app",
                )
                lifecycle(
                    package,
                    cli,
                    tmp / "Late companion user",
                    mode="later",
                    companion_package=optional,
                )
                lifecycle(optional, cli, tmp / "Default bundled user", mode="headless")
                lifecycle(optional, cli, tmp / "Explicit companion user", mode="explicit")
                reports.update(
                    companion_release=json.loads((optional / "manifest.json").read_text())[
                        "release"
                    ],
                    explicit_companion=True,
                    late_companion=True,
                )
            else:
                lifecycle(package, cli, tmp / "Headless user", mode="headless")
    finally:
        require(
            live_fingerprint() == before,
            "Live Carbon/Codex settings changed during the smoke; ownership of concurrent changes requires investigation",
        )
        if sys.exc_info()[0] is not None:
            print(
                "The fingerprints of the live Codex settings, Carbon configuration and launchd registrations remained unchanged.",
                file=sys.stderr,
            )
    print(
        json.dumps(
            {
                **reports,
                "headless_preserved_unowned_app": True,
                "native_initialization": True,
                "launchd_bootstrapped": True,
                "default_activated_and_restored": True,
                "disable_unloaded_exact_label": True,
                "ordinary_project_settings_retained": True,
                "live_settings_unchanged": True,
                "model_calls": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
