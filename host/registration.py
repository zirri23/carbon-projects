"""Atomically register or conditionally restore just this provider and its two native tools."""
import hashlib
import json
import os
from pathlib import Path
import tomllib
from urllib.parse import urlparse
from mac_native import Native
from contextlib import closing

SCOPES=(("model_providers","carbon_mac"),("mcp_servers","carbon_workspace"))
from site_config import runtime_python, SUPPORT

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()

def exempt(cfg):
    copy={**cfg}
    for group,key in SCOPES:
        items=dict(copy.get(group) or {});items.pop(key,None)
        if items: copy[group]=items
        else: copy.pop(group,None)
    return digest(copy)

def install_tables(reg,state,code):
    reg=dict(reg)
    if reg.pop("id",None)!="carbon_mac" or reg.pop("model",None)!="gemini-4-carbon-high":
        raise ValueError("Unexpected provider identity.")
    addr=urlparse(reg["base_url"])
    if addr.scheme!="http" or addr.netloc!=f"127.0.0.1:{addr.port}" or addr.path!="/v1" or addr.query or addr.fragment or not 1023<addr.port<65536:
        raise ValueError("Expected the authenticated local loopback provider.")
    if reg.get("requires_openai_auth") is not False or reg.get("supports_websockets") is not False or reg.get("wire_api")!="responses" or set(reg.get("http_headers") or {})!={"X-Carbon-Local"} or len(reg["http_headers"]["X-Carbon-Local"])<32 or reg.get("request_max_retries")!=0 or reg.get("stream_max_retries")!=0:
        raise ValueError("Unexpected transport, authentication or retry settings.")
    expected={"base_url","wire_api","requires_openai_auth","supports_websockets","request_max_retries","stream_max_retries","stream_idle_timeout_ms","http_headers"}
    if "model_catalog_url" in reg:
        if reg["model_catalog_url"]!=f"http://127.0.0.1:{addr.port}/codex/models": raise ValueError("Provider catalog must stay on the private local service.")
        expected.add("model_catalog_url")
    if set(reg)!=expected: raise ValueError("Unexpected native provider settings.")
    reg["name"]="Gemini 4 Carbon High"
    return [reg,{"command":runtime_python(),"env":{"CARBON_PROJECTS_SUPPORT":str(SUPPORT)},"args":["-B",str(code/"native_tools.py"),"--state",str(state),"mcp"],
                 "enabled_tools":["review_changes","apply_and_test"]}]

def tables(cfg):
    return [cfg.get(group,{}).get(key) for group,key in SCOPES]

def change(action, home, sqlite_home, state, code):
    config=home/"config.toml"; receipt=state/"native-registration.json"
    current=tomllib.loads(config.read_text()) if config.exists() else {}
    values=tables(current); env={**os.environ,"CODEX_HOME":str(home),"CODEX_SQLITE_HOME":str(sqlite_home)}
    if action=="add":
        desired=install_tables(json.loads((state/"registration.json").read_text()),state,code)
        if any(x is not None for x in values): raise ValueError("Scoped native entries already exist. Refusing to replace them.")
        before=[None,None]
    else:
        old=json.loads(receipt.read_text())
        if digest(values)!=old["target_digest"]: raise ValueError("The native provider or MCP entry changed. Conditional rollback declined.")
        desired=[None,None];before=values
    with closing(Native(code,env)) as n:
        cfg=n.call("config/read",{"includeLayers":True})
        layer=next((x for x in cfg["layers"] if x["name"].get("file")==str(config)),None)
        edits=[{"keyPath":group+"."+key,"value":v,"mergeStrategy":"replace"} for (group,key),v in zip(SCOPES,desired)]
        params={"filePath":str(config),"edits":edits,"reloadUserConfig":False}
        if layer: params["expectedVersion"]=layer["version"]
        if action=="add":
            # Precommit a rollback receipt before the atomic native config write.
            rec={"before_empty":True,"target_digest":digest(desired),"other_digest":exempt(current),"default_before":current.get("model_provider","openai")}
            with receipt.open("x") as record:
                json.dump(rec,record);record.flush();os.fsync(record.fileno())
        n.call("config/batchWrite",params)
    after=tomllib.loads(config.read_text())
    if tables(after)!=desired or exempt(current)!=exempt(after): raise RuntimeError("Native configuration postcondition failed.")
    return {"default":after.get("model_provider","openai"),"scoped_tables_installed":action=="add","other_config_preserved":True}
