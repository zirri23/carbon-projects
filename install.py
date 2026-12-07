#!/usr/bin/env python3
"""Install the local Carbon provider and workspace tools, or restore the previous Codex configuration."""
from contextlib import closing
from pathlib import Path
import argparse
import fcntl
import hashlib
import json
import os
import plistlib
import secrets
import shutil
import socket
import subprocess
import sys
import time
import re
import tomllib

# A built release contains install.py, host/ and provider/. The Finder companion is optional.
PACKAGE=Path(__file__).resolve().parent
sys.path.insert(0,str(PACKAGE/"host"))
from registration import change, digest, tables
from mac_native import Native
from launcher import connect
from site_config import SUPPORT, SITE_FILE, codex_cli, settings, volume_of

PYTHON = sys.executable
DOMAIN = f"gui/{os.getuid()}"
APP = Path.home() / "Applications/Carbon Projects.app"
FALLBACK_HOME = SUPPORT
GUARD = SUPPORT / "service"
REGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"

def select_site(config):
    global ROOT, LABEL, TARGET, AGENT
    ROOT = Path(config["root"])
    LABEL = config["label"]
    TARGET = f"{DOMAIN}/{LABEL}"
    AGENT = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")

def owner_directory(path):
    path = path.expanduser().absolute()
    if path.resolve(strict=True) != path or not path.is_dir() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022:
        raise ValueError("Choose an existing owner-controlled directory without symlinks.")
    return path

def executable(path):
    p = Path(path).expanduser().absolute()
    if not p.is_file() or not os.access(p, os.X_OK):
        raise ValueError("Program unavailable: "+p.name)
    return str(p)

def configure(args):
    if sys.platform != "darwin" or sys.version_info < (3,11) or os.getuid() == 0:
        raise ValueError("Run setup as your signed-in macOS user with Python 3.11 or newer.")
    SUPPORT.mkdir(mode=0o700, parents=True, exist_ok=True)
    owner_directory(SUPPORT)
    if SUPPORT.stat().st_mode & 0o077:
        raise ValueError("The Carbon Projects support directory must permit only its owner.")
    storage = args.storage or SUPPORT / "Storage"
    if not args.storage: storage.mkdir(mode=0o700,exist_ok=True)
    storage = owner_directory(storage)
    scratch = args.scratch or storage / "Scratch"
    if not args.scratch: scratch.mkdir(mode=0o700,exist_ok=True)
    scratch = owner_directory(scratch)
    home = (args.codex_home or Path(os.environ.get("CODEX_HOME",Path.home()/".codex"))).expanduser().resolve(strict=True)
    candidates = [Path(os.environ["CODEX_SQLITE_HOME"])] if os.environ.get("CODEX_SQLITE_HOME") else [home,home/"live-sqlite"]
    db = args.sqlite_home or next((p for p in candidates if (p/"state_5.sqlite").is_file()),None)
    if not db or not (Path(db)/"state_5.sqlite").is_file():
        raise ValueError("Open Codex for Mac first or specify --sqlite-home.")
    if not (home/".codex-global-state.sqlite").is_file():
        raise ValueError("Open the Mac app and save a local project to initialize its desktop index.")
    cli = executable(args.codex_cli or codex_cli())
    agy = executable(args.agy or shutil.which("agy") or Path.home()/".local/bin/agy")
    if not re.fullmatch(r"[A-Za-z0-9]+(?:[.-][A-Za-z0-9_-]+)+",args.label):
        raise ValueError("Expected a dotted launchd service label.")
    node = args.node or shutil.which("node")
    return {"root":str(storage/"CarbonProjects"),"storage_mount":str(volume_of(storage)),
            "scratch":str(scratch),"scratch_mount":str(volume_of(scratch)),
            "allocator":executable(args.allocator) if args.allocator else None,
            "python":executable(sys.executable),"agy":agy,"codex_cli":cli,"node":executable(node) if node else None,
            "label":args.label,"codex_home":str(home),"sqlite_home":str(Path(db).expanduser().resolve(strict=True))}

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def manifest_tree(folder):
    return {str(p.relative_to(folder)):sha(p) for p in sorted(folder.rglob("*")) if p.is_file()}

def write_json(p,obj):
    with p.open("x") as f:
        json.dump(obj,f,indent=2);f.flush();os.fsync(f.fileno())

def launch_plist(code, state, port):
    return {"Label":LABEL,"ProgramArguments":[PYTHON,"-E","-s","-B",str(GUARD/"launch_guard.py"),str(code/"coordinator.py"),str(state),str(port)],
             "Sockets":{"CarbonResponses":{"SockType":"stream","SockFamily":"IPv4","SockNodeName":"127.0.0.1","SockServiceName":str(port)}},
             "RunAtLoad":True,"ThrottleInterval":10,"WorkingDirectory":"/",
             "EnvironmentVariables":{"PATH":"/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin","TMPDIR":str(state/"tmp"),"CARBON_PROJECTS_SUPPORT":str(SUPPORT),"HOME":str(Path.home())},
             "ProcessType":"Background","StandardOutPath":"/dev/null","StandardErrorPath":"/dev/null"}

def invoke(*args, check=True):
    return subprocess.run(args,check=check,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode

def installed(root):
    return json.loads((root/"installation.json").read_text())

def activate(with_companion=False):
    site = settings()
    home=Path(site["codex_home"]);sqlite_home=Path(site["sqlite_home"])
    if not (sqlite_home/"state_5.sqlite").is_file(): raise ValueError("The active Codex host database is unavailable.")
    if not os.access(PYTHON,os.X_OK): raise ValueError("The Mac fallback runtime is unavailable.")
    prior=tomllib.loads((home/"config.toml").read_text()) if (home/"config.toml").is_file() else {}
    if any(x is not None for x in tables(prior)): raise ValueError("A native provider or tool server already uses this ID.")
    with closing(Native(PACKAGE,{**os.environ,"CODEX_HOME":str(home),"CODEX_SQLITE_HOME":str(sqlite_home)})) as native:
        page=native.call("thread/list",{"limit":1,"modelProviders":["openai"],"currentAccountOnly":True})
        baseline=({"old_chat":page["data"][0]["id"],"provider":page["data"][0]["modelProvider"],"model":page["data"][0]["model"]} if page["data"] else {})
    inputs=json.loads((PACKAGE/"manifest.json").read_text()); release=inputs["release"]
    if not release or any(c not in "0123456789abcdef" for c in release): raise ValueError("Invalid release address.")
    for rel,expected in inputs["files"].items():
        src=PACKAGE/rel
        if src.resolve()!=src or not src.is_file() or sha(src)!=expected: raise ValueError("Package checksum mismatch.")
    if not all((PACKAGE/"provider"/f).is_file() for f in ("coordinator.py","native_tools.py","launch_socket.py","membership.py")): raise ValueError("The matched provider release is incomplete.")
    with closing(socket.socket()) as pick:
        pick.bind(("127.0.0.1",0));port=pick.getsockname()[1]
    root=ROOT;state=root/"state";code=root/"releases"/release/"provider"
    root.mkdir(mode=0o700);state.mkdir(mode=0o700);(state/"tmp").mkdir(mode=0o700);code.parent.mkdir(parents=True,mode=0o700)
    shutil.copytree(PACKAGE/"provider",code)
    shutil.copytree(PACKAGE/"host",code.parent/"host")
    shutil.copy2(__file__,root/"install.py")
    shutil.copytree(PACKAGE/"host",root/"host")
    host={"provider_code":str(code),"codex_home":str(home),"sqlite_home":str(sqlite_home)}
    host["launch_label"]=LABEL
    write_json(state/"host.json",host)
    with closing(connect(state)): pass
    FALLBACK_HOME.mkdir(mode=0o700,parents=True,exist_ok=True)
    if FALLBACK_HOME.resolve()!=FALLBACK_HOME or FALLBACK_HOME.stat().st_mode&0o077: raise ValueError("Private local recovery storage is required.")
    GUARD.mkdir(mode=0o700)
    for filename in ("launch_guard.py","launch_socket.py","site_config.py"):shutil.copy2(PACKAGE/"host"/filename,GUARD/filename)
    write_json(GUARD/"standard-host.json",{"home":str(home),"sqlite_home":str(sqlite_home),"legacy_model":prior.get("model")})

    write_json(state/"continuity.json",baseline)
    AGENT.parent.mkdir(parents=True,exist_ok=True)
    payload=plistlib.dumps(launch_plist(code,state,port))
    with AGENT.open("xb") as f:f.write(payload)
    if with_companion:
        install_gui()
    record={"label":LABEL,"launch_plist_sha":sha(AGENT),"guard_tree_digest":digest(manifest_tree(GUARD)),"owns_companion":with_companion,"app_tree_digest":digest(manifest_tree(APP)) if with_companion else None,"release":release,**host}
    write_json(root/"installation.json",record)
    # The service checks this private predeclared port against its launchd descriptor.
    write_json(state/"registration.json",{"base_url":f"http://127.0.0.1:{port}/v1","http_headers":{"X-Carbon-Local":secrets.token_hex(32)}})
    try:
        invoke("/bin/launchctl","bootstrap",DOMAIN,str(AGENT))
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            if (state/"tool-registration.json").is_file() and json.loads((state/"registration.json").read_text()).get("id")=="carbon_mac": break
            time.sleep(.1)
        reg=json.loads((state/"registration.json").read_text())
        if reg.get("id")!="carbon_mac":raise ValueError("The launchd provider did not acknowledge the reserved socket and registration.")
        if reg.get("base_url")!=f"http://127.0.0.1:{port}/v1": raise ValueError("Launchd socket identity mismatch.")
        change("add",home,sqlite_home,state,code)
        if with_companion: invoke(REGISTER,"-f",str(APP))
    except BaseException:
        rollback()
        raise
    print("Carbon Projects is installed. The stock Codex provider default is unchanged.")

def rollback():
    root=ROOT; state=root/"state"; record=installed(root);home=Path(record["codex_home"]);sqlite_home=Path(record["sqlite_home"]);code=Path(record["provider_code"])
    from default_switch import LOCAL,switch
    if AGENT.exists() and sha(AGENT)!=record["launch_plist_sha"]: raise ValueError("LaunchAgent was edited. Conditional rollback stopped.")
    if GUARD.exists() and digest(manifest_tree(GUARD))!=record["guard_tree_digest"]: raise ValueError("The Mac service guard changed. Conditional rollback stopped.")
    owns_app = record.get("owns_companion", bool(record.get("app_tree_digest")))
    if owns_app and APP.exists() and digest(manifest_tree(APP))!=record["app_tree_digest"]: raise ValueError("Installed chooser was edited. Conditional rollback stopped.")
    # Abort before disconnecting a live worker or starting a partial config rollback.
    leases=[]
    try:
        for lock in state.glob("chats/*/turn.lock"):
            f=lock.open("ab");leases.append(f)
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise ValueError("A Carbon turn is active. Finish it, then disable.")
        if (LOCAL/"defaults-recovery.json").is_file(): switch(False,state)
        cfg=tomllib.loads((home/"config.toml").read_text()) if (home/"config.toml").is_file() else {};values=tables(cfg)
        if any(v is not None for v in values):
            change("remove",home,sqlite_home,state,code)
        # Remove user-facing registration first. macOS releases the reserved port only after bootout.
        if not invoke("/bin/launchctl","print",TARGET,check=False):invoke("/bin/launchctl","bootout",TARGET)
        if AGENT.exists(): AGENT.unlink()
        if owns_app and APP.exists():
            invoke(REGISTER,"-u",str(APP),check=False)
            shutil.rmtree(APP)
        if GUARD.exists(): shutil.rmtree(GUARD)
        for name in ("registration.json","tool-registration.json"):
            (state/name).unlink(missing_ok=True)
    finally:
        for f in leases:f.close()
    print("Carbon provider, tool registration and service disabled. Chat history, source files and evidence are retained.")

def install_gui():
    signed = PACKAGE / "Carbon Projects.app"
    if not signed.is_dir() or invoke("/usr/bin/codesign","--verify","--deep","--strict",str(signed),check=False):
        raise ValueError("Build a signed companion locally with build.py --companion first.")
    if APP.exists() or APP.is_symlink():
        raise ValueError("An app with that name already exists in ~/Applications.")
    APP.parent.mkdir(parents=True,exist_ok=True)
    shutil.copytree(signed,APP)

def add_companion():
    record=installed(ROOT)
    if record.get("app_tree_digest"):
        if APP.is_dir() and digest(manifest_tree(APP))==record["app_tree_digest"]:
            print("The optional Carbon Projects app is already installed.")
            return
        raise ValueError("The installed companion changed. Inspect it before replacing.")
    manifest=json.loads((PACKAGE/"manifest.json").read_text())["files"]
    for name,checksum in manifest.items():
        path=PACKAGE/name
        if path.resolve()!=path or not path.is_file() or sha(path)!=checksum:
            raise ValueError("Package checksum mismatch.")
    host=Path(record["provider_code"]).parent/"host"
    if manifest_tree(host)!=manifest_tree(PACKAGE/"host"):
        raise ValueError("The companion must be built from the installed host source revision.")
    install_gui()
    app_hash=digest(manifest_tree(APP))
    try:
        invoke(REGISTER,"-f",str(APP))
        new=ROOT/("installation-"+secrets.token_hex(8)+".json")
        write_json(new,{**record,"owns_companion":True,"app_tree_digest":app_hash})
        os.replace(new,ROOT/"installation.json")
    except BaseException:
        if digest(manifest_tree(APP))==app_hash:shutil.rmtree(APP)
        raise
    print("Carbon Projects is available in ~/Applications and Spotlight.")

def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="action",required=True)
    install=commands.add_parser("install",help="Register the provider and local workspace tools.")
    install.add_argument("--companion",action="store_true",help="Install the optional separately built Finder companion.")
    commands.add_parser("companion",help="Add the optional Finder companion to this installation.")
    for name in ("storage","scratch","codex-home","sqlite-home","codex-cli","agy","node","allocator"):
        install.add_argument("--"+name,type=Path)
    install.add_argument("--label",default="io.github.zirri23.carbon-projects")
    for name,help_text in (("enable","Select Carbon for new stock chats."),("restore","Restore your prior default."),
                           ("disable","Remove the integration and retain local project history.")):
        commands.add_parser(name,help=help_text)
    args=parser.parse_args()
    if args.action=="install":
        if SITE_FILE.exists():
            raise ValueError("An installation receipt already exists. Use restore or disable first.")
        config=configure(args)
        select_site(config)
        for dest in ((ROOT,AGENT,GUARD,APP) if args.companion else (ROOT,AGENT,GUARD)):
            if dest.exists() or dest.is_symlink():
                raise ValueError("An installation destination already exists: "+str(dest))
        if not (PACKAGE/"manifest.json").is_file():
            raise ValueError("Run build.py and use the installer in its output directory.")
        if args.companion and not (PACKAGE/"Carbon Projects.app").is_dir():
            raise ValueError("Build with --companion to include the optional app.")
        write_json(SITE_FILE,config)
        try:
            activate(args.companion)
        except BaseException:
            if not ROOT.exists() and settings()==config:
                SITE_FILE.unlink()
            elif (ROOT/"installation.json").is_file() and not any(p.exists() for p in ((AGENT,GUARD,APP) if args.companion else (AGENT,GUARD))):
                native=Path(config["codex_home"])/"config.toml"
                current=tomllib.loads(native.read_text()) if native.is_file() else {}
                if tables(current)==[None,None] and settings()==config:
                    saved=ROOT.with_name(ROOT.name+".incomplete-"+str(time.time_ns()))
                    ROOT.rename(saved)
                    SITE_FILE.rename(SUPPORT/("site-incomplete-"+str(time.time_ns())+".json"))
            raise
        return
    config=settings()
    if not config:raise ValueError("Carbon Projects is not installed.")
    select_site(config)
    if args.action=="companion":
        add_companion()
        return
    if args.action=="disable":
        rollback()
        saved=ROOT.with_name(ROOT.name+".disabled-"+str(time.time_ns()))
        ROOT.rename(saved)
        SITE_FILE.rename(SUPPORT/("site-disabled-"+str(time.time_ns())+".json"))
        print("Archived the previous local state at "+str(saved))
    else:
        from default_switch import switch
        print(switch(args.action=="enable",ROOT/"state"))

if __name__=="__main__":
    try:main()
    except (OSError,RuntimeError,ValueError,subprocess.SubprocessError) as exc:
        print("Carbon Projects: "+str(exc)[:320],file=sys.stderr);sys.exit(1)
