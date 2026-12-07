#!/usr/bin/env python3
"""Verify package registration and native defaults with the real local provider in the foreground.

This complementary test does not install a Finder app or ask launchd to access any volume.
Pass a built artifact with --package; the package and synthetic profile may live on any user-selected test storage.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import tomllib

import smoke_install_macos as common

# Import the built package inside the isolated subprocess after giving it its private environment.
BOOTSTRAP = """
from contextlib import closing
import json,os,sys
from pathlib import Path
from types import SimpleNamespace
package,storage,scratch,home,db,cli,agy=map(Path,sys.argv[1:])
sys.path.insert(0,str(package));import install
os.umask(0o077)
options=SimpleNamespace(storage=storage,scratch=scratch,codex_home=home,sqlite_home=db,
                        codex_cli=cli,agy=agy,label="org.carbonprojects.foreground.fixture",allocator=None,node=None)
site=install.configure(options);install.write_json(install.SITE_FILE,site)
state=Path(site['root'])/'state';state.mkdir(parents=True,mode=0o700)
(state/'tmp').mkdir(mode=0o700)
install.write_json(state/'host.json',{'provider_code':str(package/'provider'),'codex_home':str(home),'sqlite_home':str(db)})
with closing(install.connect(state)):pass
"""

REGISTRATION = """
import sys
from pathlib import Path
package,home,db,state=map(Path,sys.argv[1:5]);op=sys.argv[5]
sys.path.insert(0,str(package/'host'));from registration import change
change(op,home,db,state,package/'provider')
"""


def parsed(path):
    return json.loads(path.read_text())


def settings_without_empty_namespaces(path):
    config = tomllib.loads(path.read_text())
    for key in ("model_providers", "mcp_servers"):
        if config.get(key) == {}:
            config.pop(key)
    return config


def exercise(package, cli, root):
    env, cfg, db, support, storage, scratch, project, agy, canary = common.fixture(root)
    common.native_project(cli, env, cfg, db, project)
    baseline = settings_without_empty_namespaces(cfg / "config.toml")
    source = common.sha(project / "camera.py")
    common.effective(cli, env, project, common.STANDARD, common.STANDARD_MODEL, False)
    common.run(
        [sys.executable, "-B", "-c", BOOTSTRAP, package, storage, scratch, cfg, db, cli, agy],
        env,
        cwd=package,
    )
    state = Path(parsed(support / "site.json")["root"]) / "state"
    code = package / "provider"
    op = [sys.executable, "-B", "-c", REGISTRATION, package, cfg, db, state]
    app = [sys.executable, "-B", package / "install.py"]
    check = [sys.executable, "-B", package / "verify.py"]
    registered = False
    with (root / "provider.stderr").open("w") as err:
        server = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(code / "coordinator.py"),
                "serve",
                "--require-saved-project",
                "--state",
                str(state),
            ],
            env=env,
            cwd=code,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err,
        )
        try:
            until = time.monotonic() + 12
            while (
                not (state / "tool-registration.json").exists()
                or not (state / "registration.json").exists()
            ):
                if server.poll() is not None or time.monotonic() > until:
                    raise RuntimeError("The foreground package did not acknowledge startup")
                time.sleep(0.05)
            common.run([*op, "add"], env, cwd=package)
            registered = True
            for action, provider, model in [
                (None, common.STANDARD, common.STANDARD_MODEL),
                ("enable", common.CARBON, common.CARBON_MODEL),
                ("restore", common.STANDARD, common.STANDARD_MODEL),
            ]:
                if action:
                    common.run([*app, action], env, cwd=package)
                live = json.loads(common.run(check, env, cwd=package).stdout)
                common.require(
                    live["effective_provider"] == provider
                    and live["saved_local_projects"] == 1
                    and live["native_project_matches"] == 1,
                    "The release verifier did not observe the intended native provider/project",
                )
                common.effective(cli, env, project, provider, model, True)
            common.run([*op, "remove"], env, cwd=package)
            registered = False
            common.effective(cli, env, project, common.STANDARD, common.STANDARD_MODEL, False)
            common.require(
                settings_without_empty_namespaces(cfg / "config.toml") == baseline,
                "Unrelated settings changed across the foreground lifecycle",
            )
            common.require(
                common.sha(project / "camera.py") == source and not canary.exists(),
                "The fixture source changed or the fake AGY command ran",
            )
        finally:
            if registered:
                common.run([*op, "remove"], env, cwd=package, checked=False)
            server.terminate()
            try:
                server.wait(timeout=6)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
    return {
        "foreground_native_config_lifecycle": "passed",
        "verified_stages": ["standard", "register", "enable", "restore", "remove"],
        "release_verifier_readbacks": 3,
        "isolated_model_initializations_without_turns": 5,
        "model_calls": 0,
        "launchd_or_finder_installation_exercised": False,
    }


def main():
    if sys.platform != "darwin" or sys.version_info < (3, 11):
        raise SystemExit("Requires macOS and Python 3.11+")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--scratch-parent", type=Path)
    parser.add_argument("--codex-cli")
    opts = parser.parse_args()
    package = opts.package.resolve(strict=True)
    before = common.live_fingerprint()
    try:
        with tempfile.TemporaryDirectory(
            prefix="carbon-foreground-check-", dir=opts.scratch_parent
        ) as dirname:
            result = exercise(
                package, common.find_native(opts.codex_cli), Path(dirname).resolve(strict=True)
            )
    finally:
        common.require(
            before == common.live_fingerprint(), "Live settings changed during the foreground check"
        )
    print(json.dumps(dict(result, live_settings_unchanged=True)))


if __name__ == "__main__":
    main()
