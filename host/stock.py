"""Backend for the Mac chooser. JSON via stdin/stdout; the stock Mac app owns interactive turns."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
import sqlite3
from pathlib import Path
import sys
from urllib.parse import urlparse
from uuid import UUID

from catalog import desktop_projects, native_id_for
from launcher import DEFAULT_STATE, ENGINE, PROVIDER, connect, enable_discovery, invoke_local, printable
from launch_scope import verify
from mac_native import Native
from membership import admits


def catalog_chats(records, projects, sqlite_home):
    selected = [(tid, project, title, mode) for tid, project, title, mode in records if project in projects]
    names = {}
    automatic = [tid for tid, _, title, _ in selected if title == "Carbon project chat"]
    if automatic:
        uri = (Path(sqlite_home) / "state_5.sqlite").as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=1)) as native:
                for i in range(0, len(automatic), 400):
                    group = automatic[i:i + 400]
                    parameters = ",".join("?" for _ in group)
                    query = ("SELECT id, COALESCE(NULLIF(name,''), NULLIF(title,'')) FROM threads "
                             "WHERE model_provider='carbon_mac' AND id IN (" + parameters + ")")
                    names.update((key, value) for key, value in native.execute(query, group) if value)
        except sqlite3.Error:
            pass  # An older or unavailable native index can still show the local titles.
    return [{"id":tid, "project":project, "title":names.get(tid, title), "mode":mode}
            for tid, project, title, mode in selected]

def outcome(state, tid):
    source=state/"chats"/tid/"evidence.json"
    if not source.is_file():
        return "No provider receipt yet."
    d=json.loads(source.read_text()); calls=d.get("google_calls",[]); children=d.get("child_handoffs",[]); edits=d.get("worker_edits",[]); integrations=d.get("integrations",[])
    observed=sorted({c["model"] for c in calls if c.get("model")})
    child_models=sorted({c["model"] for c in children if c.get("model")})
    latest=(d.get("native_requests") or [{}])[-1]
    elapsed=max(0,latest.get("finished",0)-latest.get("started",0))
    latest_google=calls[-1] if calls else {}
    quota=any("quota" in str(x.get("error","")).lower() for x in calls[-1:])
    return "\n".join([
        "Native provider  "+str(d.get("provider",PROVIDER)),
        "Coordinator  "+(ENGINE if not observed else ", ".join(observed)),
        f"Carbon file-edit receipts  {len(edits)}",
        f"Carbon subagent handoffs  {len(children)}"+(" ("+", ".join(child_models)+")" if child_models else ""),
        "Last verified integration  "+(str(integrations[-1].get("status","recorded")) if integrations else "none"),
        "Last native response  "+str(latest.get("status","not started"))+(f" ({elapsed:.1f}s)" if elapsed else ""),
        "Google quota  "+("exhausted on the last call" if quota else "no exhaustion reported on the last call" if calls else "unused"),
        "OpenAI fallback  disabled",
    ])


def endpoint_ready(state, config, code):
    reg=json.loads((state/"registration.json").read_text()); url=urlparse(reg["base_url"])
    entry=(config.get("model_providers") or {}).get(PROVIDER) or {}
    if reg["id"]!=PROVIDER or reg["model"]!=ENGINE or url.scheme!="http" or url.hostname!="127.0.0.1" or not url.port or url.path!="/v1":
        raise ValueError("Local Carbon provider identity changed.")
    if entry.get("base_url")!=reg["base_url"] or entry.get("http_headers")!=reg["http_headers"] or entry.get("requires_openai_auth") is not False:
        raise ValueError("The stock Codex provider registration does not match the local service.")
    mcp=(config.get("mcp_servers") or {}).get("carbon_workspace") or {}
    expected=["-B",str(code/"native_tools.py"),"--state",str(state),"mcp"]
    if mcp.get("args")!=expected or mcp.get("enabled") is False:
        raise ValueError("The stock Codex workspace tools are disabled or their registration changed.")
    if Path(mcp.get("command") or "/").resolve()!=Path(sys.executable).resolve():
        raise ValueError("The workspace tool executable changed.")
    with closing(HTTPConnection("127.0.0.1",url.port,timeout=3)) as conn:
        conn.connect()


def run(state, op, data):
    if op in {"standard-list","standard-open","standard-new"}:
        from standard import standard
        return standard(state,op,data)
    if op in {"default-enable","default-restore"}:
        from default_switch import switch
        return {"status":switch(op=="default-enable",state)}
    if not (state/"host.json").is_file():
        raise ValueError("Mount the encrypted development volume for Carbon, or use Standard Codex.")
    user=json.loads((state/"host.json").read_text()); home=Path(user["codex_home"]);code=Path(user["provider_code"]).resolve(strict=True)
    os.environ.update(CODEX_HOME=str(home),CODEX_SQLITE_HOME=user["sqlite_home"])
    projects=desktop_projects(home)
    with closing(connect(state)) as db:
        if op=="catalog":
            records=db.execute("SELECT id,project,title,live FROM chats ORDER BY rowid DESC").fetchall()
            return {"projects":[{"id":k,"name":v["name"],"roots":[str(p) for p in v["roots"]],
                      "profile":json.loads((db.execute("SELECT scope FROM profiles WHERE project=?",(k,)).fetchone() or ["null"])[0])}
                      for k,v in projects.items()],
                    "chats":catalog_chats(records, projects, user["sqlite_home"])}
        if op=="status":
            tid=str(UUID(data["thread"]))
            if not db.execute("SELECT 1 FROM chats WHERE id=?",(tid,)).fetchone(): raise ValueError("Unknown launcher chat.")
            return {"status":outcome(state,tid)}
        if op=="revoke":
            tid=str(UUID(data["thread"]))
            if not db.execute("SELECT 1 FROM chats WHERE id=?",(tid,)).fetchone(): raise ValueError("Unknown launcher chat.")
            with db: db.execute("UPDATE chats SET live=0 WHERE id=?",(tid,))
            invoke_local(code,"coordinator.py","revoke","--state",state,"--thread",tid)
            return {"revoked":True}
        if op=="profile":
            k=data["project"]; pr=data.get("profile")
            if k not in projects: raise ValueError("The project is no longer saved.")
            with db:
                if pr:
                    verify(pr,projects[k]["roots"]);db.execute("INSERT OR REPLACE INTO profiles VALUES(?,?)",(k,json.dumps(pr)))
                else: db.execute("DELETE FROM profiles WHERE project=?",(k,))
            return {"saved":True}
        if op not in ("new","open"): raise ValueError("Unknown action.")
        if op=="new":
            k=data["project"]; record=projects[k]; root=Path(data["root"]).resolve(strict=True)
            if root not in record["roots"]: raise ValueError("Choose a saved project root.")
            title=str(data.get("title") or "").strip() or (record["name"]+" chat")[:160]
            if not title or len(title)>160: raise ValueError("Enter a chat title of up to 160 characters.")
            scope=None if data.get("brief") else json.loads((db.execute("SELECT scope FROM profiles WHERE project=?",(k,)).fetchone() or ["null"])[0])
            argv=verify(scope,record["roots"])
        else:
            tid=str(UUID(data["thread"]))
            row=db.execute("SELECT project,root,title,scope FROM chats WHERE id=?",(tid,)).fetchone()
            if not row: raise ValueError("Unknown launcher chat.")
            k,root,title,scope=row; root=Path(root);scope=json.loads(scope)
            if k not in projects or root not in projects[k]["roots"]: raise ValueError("This project or root is no longer saved.")
            argv=verify(scope,projects[k]["roots"])
        with closing(Native(root)) as native:
            cfg=native.call("config/read",{"cwd":str(root),"includeLayers":False})["config"]
            endpoint_ready(state,cfg,code)
            if op=="new":
                native_project=native_id_for(native,projects[k]["roots"])
                params={"modelProvider":PROVIDER,"model":ENGINE,"allowProviderModelFallback":False,"cwd":str(root),
                        "runtimeWorkspaceRoots":[str(root)],"ephemeral":False,"historyMode":"paginated"}
                if native_project: params["projectId"]=native_project
                r=native.call("thread/start",params);tid=r["thread"]["id"]
                with db: db.execute("INSERT INTO chats(id,project,root,title,scope,native_project) VALUES(?,?,?,?,?,?)",(tid,k,str(root),title,json.dumps(scope),native_project))
                if r["model"]!=ENGINE or r["modelProvider"]!=PROVIDER: raise ValueError("The host selected an unexpected model.")
                native.call("thread/name/set",{"threadId":tid,"name":title})
                # An empty thread without this explicit save can pick the stock default model on resume.
                native.call("thread/settings/update",{"threadId":tid,"model":ENGINE})
            else:
                old=native.call("thread/read",{"threadId":tid,"includeTurns":False})["thread"]
                if old["modelProvider"]!=PROVIDER or old["model"]!=ENGINE or Path(old["cwd"])!=root:
                    raise ValueError("The native chat identity or chosen model changed. Use its existing host or start a new Carbon chat.")
            with db: db.execute("UPDATE chats SET live=2 WHERE id=?",(tid,))
            try:
                if not admits(state,tid): raise ValueError("This chat no longer belongs to its saved project.")
                binding=state/"chats"/tid/"binding.json"
                if scope and binding.is_file():
                    current=json.loads(binding.read_text());rev=argv[argv.index("--revision")+1]
                    if current["revision"]!=rev:
                        invoke_local(code,"coordinator.py","refresh","--state",state,"--thread",tid,"--revision",rev)
                invoke_local(code,"coordinator.py","bind","--state",state,"--thread",tid,*argv)
                if op == "new" and not scope and not data.get("brief"):
                    enable_discovery(state, tid, root)

            except BaseException:
                with db: db.execute("UPDATE chats SET live=0 WHERE id=?",(tid,))
                raise
        # Native.close released the writer before the GUI calls NSWorkspace.open.
        return {"thread":tid,"url":"codex://threads/"+tid}

def main():
    os.umask(0o077)
    state=Path(os.environ.get("CARBON_MAC_STATE",str(DEFAULT_STATE))).absolute()
    try: result=run(state,sys.argv[1],json.load(sys.stdin))
    except (OSError,ValueError,KeyError,RuntimeError) as e:
        print(json.dumps({"error":printable(e)[:450]}));return 1
    print(json.dumps(result));return 0
if __name__=="__main__":sys.exit(main())
