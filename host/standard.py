"""Open existing OpenAI history or start an explicitly standard chat without flipping global defaults."""
from contextlib import closing
import json
import os
import re
from pathlib import Path
import uuid
from catalog import desktop_projects,native_id_for
from default_switch import LOCAL
from mac_native import Native

def paths(state):
    receipt=LOCAL/"defaults-recovery.json"
    if receipt.is_file():
        d=json.loads(receipt.read_text());return Path(d["home"]),Path(d["sqlite_home"]),d["legacy_model"]
    baseline=LOCAL/"service"/"standard-host.json"
    if baseline.is_file():
        d=json.loads(baseline.read_text());return Path(d["home"]),Path(d["sqlite_home"]),d.get("legacy_model")
    d=json.loads((state/"host.json").read_text());return Path(d["codex_home"]),Path(d["sqlite_home"]),None

def standard(state,mode,payload):
    home,db,preferred=paths(state);environ={**os.environ,"CODEX_HOME":str(home),"CODEX_SQLITE_HOME":str(db)}
    with closing(Native(home,environ)) as native:
        if mode=="standard-list":
            opts={"modelProviders":["openai"],"currentAccountOnly":True,"limit":60,"sortKey":"updated_at","sortDirection":"desc"}
            if payload.get("cursor"):opts["cursor"]=payload["cursor"]
            if payload.get("search"):opts["searchTerm"]=str(payload["search"])
            r=native.call("thread/list",opts)
            return {"chats":[{"id":v["id"],"title":v.get("name") or "Untitled Codex chat"} for v in r["data"]],"next":r["nextCursor"]}
        if mode=="standard-open":
            tid=str(uuid.UUID(payload["thread"]))
            found=native.call("thread/list",{"modelProviders":["openai"],"currentAccountOnly":True,"includedThreadIds":[tid],"limit":1})["data"]
            if not found:raise ValueError("This chat is not in this account's standard Codex history.")
        elif mode=="standard-new":
            title=payload["title"].strip()
            if not title or len(title)>160:raise ValueError("Enter a short chat title.")
            projects=desktop_projects(home); project=payload.get("project")
            if project:
                root=Path(payload["root"]).resolve(strict=True)
                if project not in projects or root not in projects[project]["roots"]:raise ValueError("The project is no longer saved.")
                pid=native_id_for(native,projects[project]["roots"])
            else:
                # The user's standard standalone chat gets a unique empty workspace on the verified development volume.
                if state.resolve()!=state or not state.is_dir():raise ValueError("Mount the encrypted development volume to start a new standalone local chat.")
                root=state/"standard-workspaces"/str(uuid.uuid4());root.mkdir(mode=0o700,parents=True);pid=None
            models=native.call("model/list",{"modelProvider":"openai","limit":100})["data"]
            if not preferred:
                cfg=native.call("config/read",{"includeLayers":False,"cwd":str(root)})["config"]
                preferred=cfg.get("model") if cfg.get("model_provider") in (None,"openai") else None
            requested=preferred or next(x["model"] for x in models if x.get("isDefault"))
            if requested not in {m["model"] for m in models}:raise ValueError("The previous standard model is not currently available in the account's picker.")
            opts={"model":requested,"modelProvider":"openai","allowProviderModelFallback":False,"cwd":str(root),"runtimeWorkspaceRoots":[str(root)],"historyMode":"paginated","ephemeral":False}
            if payload.get("handoff_source") is not None:
                tag = payload["handoff_source"]
                if not isinstance(tag, str) or not re.fullmatch(r"carbon_handoff_[0-9a-f]{32}", tag):
                    raise ValueError("Invalid local handoff identifier.")
                opts["threadSource"] = tag
            if pid:opts["projectId"]=pid
            res=native.call("thread/start",opts);tid=res["thread"]["id"]
            if (res["modelProvider"],res["model"])!=("openai",requested):raise ValueError("The host did not select the intended standard provider and model.")
            native.call("thread/name/set",{"threadId":tid,"name":title})
            native.call("thread/settings/update",{"threadId":tid,"model":requested})
        else:raise ValueError("Unknown standard operation.")
    return {"thread":tid,"url":"codex://threads/"+tid}
