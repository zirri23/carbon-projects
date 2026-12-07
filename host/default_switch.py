"""Reversible native model/provider pair transaction. A small non-secret Mac receipt supports offline restore."""
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib
from mac_native import Native

MODEL="gemini-4-carbon-high"
PROVIDER="carbon_mac"
KEYS=("model","model_provider")
from site_config import SUPPORT as LOCAL

def current(cfg):
    return {k:{"present":k in cfg,"value":cfg.get(k)} for k in KEYS}

def read(path):
    return tomllib.loads(path.read_text()) if path.exists() else {}

def target():
    return current({"model":MODEL,"model_provider":PROVIDER})

def store(path,data):
    tmp=path.with_name(path.name+".new")
    fd=os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    try:
        with os.fdopen(fd,"w") as out:json.dump(data,out);out.flush();os.fsync(out.fileno())
        os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)

def edit(home,sqlite_home,before,after):
    file=home/"config.toml";start=read(file)
    if current(start)!=before: raise ValueError("The current model settings were edited. They were preserved.")
    env={**os.environ,"CODEX_HOME":str(home),"CODEX_SQLITE_HOME":str(sqlite_home)}
    with closing(Native(home,env)) as native:
        response=native.call("config/read",{"includeLayers":True});layer=next((l for l in response["layers"] if l["name"].get("file")==str(file)),None)
        if not layer:raise ValueError("Could not locate the actual user configuration layer.")
        # Re-read after obtaining expectedVersion to avoid racing concurrent explicit model changes.
        if current(read(file))!=before:raise ValueError("The model settings just changed. Retry after review.")
        req={"filePath":str(file),"expectedVersion":layer["version"],"reloadUserConfig":False,
             "edits":[{"keyPath":k,"value":v["value"] if v["present"] else None,"mergeStrategy":"replace"} for k,v in after.items()]}
        native.call("config/batchWrite",req)
    actual=read(file)
    if current(actual)!=after or {k:v for k,v in actual.items() if k not in KEYS}!={k:v for k,v in start.items() if k not in KEYS}:raise RuntimeError("Unexpected post-write config; inspect the native config before retrying.")

def gate(host,state,enable):
    script=Path(host["provider_code"])/"coordinator.py"
    subprocess.run([sys.executable,"-B",str(script),"appwide-enable" if enable else "appwide-disable","--state",str(state)],
        check=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

def switch(enable, state, local=LOCAL):
    os.umask(0o077);local.mkdir(mode=0o700,parents=True,exist_ok=True)
    if local.resolve()!=local or local.stat().st_uid!=os.getuid() or local.stat().st_mode&0o077: raise ValueError("Private owner-only recovery storage is required.")
    record=local/"defaults-recovery.json"
    with (local/"lock").open("ab") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if enable:
            host=json.loads((state/"host.json").read_text());home=Path(host["codex_home"]);sqlite_home=Path(host["sqlite_home"])
            snap=current(read(home/"config.toml"))
            if record.exists():
                old=json.loads(record.read_text())
                if snap==target() and old["phase"]=="active":return "Carbon is already the configured native default."
                if old["phase"] not in ("restored","restored-offline"):raise ValueError("A prior default transaction needs to be reconciled first.")
            if snap["model_provider"]["value"] not in (None,"openai"):raise ValueError("An independently configured provider is already active.")
            with closing(Native(home,{**os.environ,"CODEX_HOME":str(home),"CODEX_SQLITE_HOME":str(sqlite_home)})) as n:
                available=n.call("model/list",{"modelProvider":PROVIDER,"limit":100})["data"]
                if {m['model'] for m in available}!={MODEL}:raise ValueError("The native Carbon picker is not ready.")
                legacy=n.call("model/list",{"modelProvider":"openai","limit":100})["data"]
                if not legacy:raise ValueError("The signed-in standard model picker is unavailable.")
                baseline=snap["model"]["value"] or next(x["model"] for x in legacy if x.get("isDefault"))
            previous={"phase":"preparing","home":str(home),"sqlite_home":str(sqlite_home),"previous":snap,"legacy_model":baseline,"state":str(state)}
            store(record,previous)
            try:
                gate(host,state,True);edit(home,sqlite_home,snap,target())
            except BaseException:
                if current(read(home/"config.toml"))==target():edit(home,sqlite_home,target(),snap)
                gate(host,state,False);previous["phase"]="restored";store(record,previous);raise
            previous["phase"]="active";store(record,previous)
            return "New stock Codex chats now select Carbon. Standard Codex is available in this chooser."
        if not record.exists():return "The app-wide Carbon default has not been enabled."
        old=json.loads(record.read_text());home=Path(old["home"]);sqlite_home=Path(old["sqlite_home"]);prior=old["previous"]
        if old["phase"]=="restored":return "The original default is already active."
        settings=current(read(home/"config.toml"))
        if settings==target():edit(home,sqlite_home,target(),prior)
        elif settings!=prior:raise ValueError("Your provider defaults changed independently. No settings were overwritten.")
        # Ordinary future chats are restored even when the Carbon development volume is offline.
        if (state/"host.json").is_file():
            host=json.loads((state/"host.json").read_text());gate(host,state,False);old["phase"]="restored"
        else:old["phase"]="restored-offline"
        store(record,old)
        return "Restored the previous stock model and provider."
