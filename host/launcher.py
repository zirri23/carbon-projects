#!/usr/bin/env python3
"""Local Mac entry for Carbon project chats; the stock Codex app keeps its normal defaults."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import unicodedata

from catalog import desktop_projects, native_id_for
from mac_native import Native
from membership import admits
from launch_scope import verify

ENGINE = "gemini-4-carbon-high"
PROVIDER = "carbon_mac"
from site_config import state_path
DEFAULT_STATE = state_path()
TOOLS = {"review_changes", "apply_and_test", "host_action"}


def printable(text):
    return "".join(c for c in str(text) if c in "\n\t" or not unicodedata.category(c).startswith("C"))


def connect(state):
    db=sqlite3.connect(state/"launcher.sqlite",timeout=4)
    db.executescript("""
      CREATE TABLE IF NOT EXISTS chats(id TEXT PRIMARY KEY, project TEXT NOT NULL, root TEXT NOT NULL, title TEXT NOT NULL, scope TEXT NOT NULL, live INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE IF NOT EXISTS profiles(project TEXT PRIMARY KEY, scope TEXT NOT NULL);
    """)
    if "native_project" not in {r[1] for r in db.execute("PRAGMA table_info(chats)")}:
        with db: db.execute("ALTER TABLE chats ADD COLUMN native_project TEXT")
    return db


def choose(options, title):
    if not options: raise ValueError("There are no available choices.")
    print(title)
    for index, (_, name) in enumerate(options, start=1): print(f"  {index}. {printable(name)}")
    choice=input("Choose a number (Return to cancel): ").strip()
    if not choice: raise KeyboardInterrupt()
    if not choice.isdecimal() or not 1<=int(choice)<=len(options): raise ValueError("Invalid selection.")
    return options[int(choice)-1][0]


def resolve_project(projects, chosen):
    if chosen in projects: return chosen
    matches=[key for key, value in projects.items() if value["name"].casefold() == str(chosen).casefold()]
    if len(matches)==1: return matches[0]
    if chosen is None: return choose([(key,p["name"]) for key,p in projects.items()],"Saved Codex projects")
    raise ValueError("Choose an exact, currently saved local Codex project.")


def invoke_local(code, script, *args, stdin=None):
    result = subprocess.run([sys.executable,"-B",str(code/script),*map(str,args)], input=stdin,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,text=True,cwd=code)
    if result.returncode:
        raise RuntimeError(printable(result.stderr or result.stdout).strip()[:360] or "Provider command failed.")
    return result.stdout


def native_tools(state):
    spec=json.loads((state/"tool-registration.json").read_text())
    tools=spec["tools"]
    names={t["name"] for t in tools}
    if spec["namespace"]!="carbon_workspace" or not {"review_changes","apply_and_test"}<=names<=TOOLS or len(names)!=len(tools):
        raise ValueError("Unexpected native tool registration.")
    return [{"type":"namespace","name":"carbon_workspace","description":"Work within this Carbon project's selected scope.",
             "tools":[{"type":"function","deferLoading":False,**t} for t in tools]}]


def enable_discovery(state, tid, root):
    marker = state / "chats" / tid / "project-discovery.json"
    with marker.open("x", opener=lambda path, flags: os.open(path, flags, 0o600)) as out:
        json.dump({"root": str(root)}, out)


def session(args, state, code, home, db, projects):
    new=args.action=="new"
    if new:
        project=resolve_project(projects,args.project)
        roots=projects[project]["roots"]
        root=roots[0] if len(roots)==1 else choose([(p,str(p)) for p in roots],"Workspace root")
        row=db.execute("SELECT scope FROM profiles WHERE project=?",(project,)).fetchone()
        profile=None if args.brief or not row else json.loads(row[0])
        argv=verify(profile,roots)
        title=args.title or input("Chat title: ").strip()
        if not title: raise ValueError("Enter a chat title.")
        tid=None
    else:
        tid=args.thread
        row=db.execute("SELECT project,root,title,scope FROM chats WHERE id=?",(tid,)).fetchone()
        if not row: raise ValueError("This launcher resumes only chats it created.")
        project,current_root,title,scope=row
        if project not in projects or Path(current_root) not in projects[project]["roots"]:
            raise ValueError("The original Codex project or root is no longer saved.")
        root=Path(current_root);roots=projects[project]["roots"];profile=json.loads(scope)
        argv=verify(profile,roots)
    registration=json.loads((state/"registration.json").read_text())
    if registration["id"]!=PROVIDER or registration["model"]!=ENGINE: raise RuntimeError("Provider registration changed.")
    # Warm local registration is a prerequisite. Do not open a new chat for a dead provider.
    from http.client import HTTPConnection
    from urllib.parse import urlparse
    endpoint=urlparse(registration["base_url"])
    if endpoint.hostname!="127.0.0.1" or endpoint.scheme!="http": raise RuntimeError("Expected the private loopback adapter.")
    with closing(HTTPConnection("127.0.0.1",endpoint.port,timeout=3)) as health:
        health.connect()
    with closing(Native(root)) as native:
        config=native.call("config/read",{"cwd":str(root),"includeLayers":False})["config"]
        declared=(config.get("model_providers") or {}).get(PROVIDER)
        if not declared or declared["base_url"]!=registration["base_url"] or declared.get("requires_openai_auth") is not False or declared.get("http_headers") != registration["http_headers"]:
            raise RuntimeError("The registered native provider does not match the local gateway.")
        if new:
            ident=native_id_for(native,roots)
            options={"model":ENGINE,"modelProvider":PROVIDER,"allowProviderModelFallback":False,"cwd":str(root),
                     "runtimeWorkspaceRoots":[str(root)],"ephemeral":False,"historyMode":"paginated","dynamicTools":native_tools(state)}
            if ident: options["projectId"]=ident
            result=native.call("thread/start",options)
            tid=result["thread"]["id"]
            # Make a newly allocated ID recoverable before naming or binding.
            with db: db.execute("INSERT INTO chats(id,project,root,title,scope,native_project) VALUES(?,?,?,?,?,?)",(tid,project,str(root),title,json.dumps(profile),ident))
            native.call("thread/name/set",{"threadId":tid,"name":title})
        else:
            meta=native.call("thread/read",{"threadId":tid,"includeTurns":False})["thread"]
            if meta["modelProvider"]!=PROVIDER or Path(meta["cwd"])!=root: raise ValueError("The stored chat no longer matches its Carbon project.")
            result=native.call("thread/resume",{"threadId":tid,"model":ENGINE,"modelProvider":PROVIDER,"excludeTurns":True})
        if result["modelProvider"]!=PROVIDER or result["model"]!=ENGINE: raise RuntimeError("The native host selected an unexpected provider or model. No turn was sent.")
        print(f"{printable(title)}\n{ENGINE}  ·  {tid}")
        lock_dir=state/"launcher-locks";lock_dir.mkdir(mode=0o700,exist_ok=True)
        lock=(lock_dir/tid).open("ab")
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close();raise ValueError("This Carbon chat already has an active launcher.")
        with db: db.execute("UPDATE chats SET live=1 WHERE id=?",(tid,))
        try:
            if not admits(state,tid): raise ValueError("Cannot verify the current native project membership.")
            invoke_local(code,"coordinator.py","bind","--state",state,"--thread",tid,*argv)
            if new and not profile and not args.brief:
                enable_discovery(state, tid, root)
            def handle(req):
                p=req.get("params") or {}; name=p.get("tool")
                if req.get("method")!="item/tool/call" or p.get("threadId")!=tid or p.get("namespace")!="carbon_workspace" or name not in TOOLS:
                    native.refuse(req);return
                if not admits(state,tid): native.refuse(req);return
                try:
                    value=invoke_local(code,"native_tools.py","--state",state,"--thread",tid,"invoke",name,stdin=json.dumps(p["arguments"]))
                    ok=True
                except (RuntimeError,OSError) as error:
                    value=str(error);ok=False
                native.send({"id":req["id"],"result":{"success":ok,"contentItems":[{"type":"inputText","text":value.strip()}]}})
            native.on_request=handle
            print("Enter a message for Carbon. /quit closes this chat. Signed-in app actions stay in standard Codex.")
            while True:
                try: prompt=input("\nYou > ").strip()
                except EOFError: break
                if prompt=="/quit": break
                if not prompt: continue
                if not admits(state,tid): raise ValueError("The saved project or chat is no longer eligible.")
                res=native.call("turn/start",{"threadId":tid,"input":[{"type":"text","text":prompt,"text_elements":[]}]})
                turn=res["turn"]["id"]
                while True:
                    try: item=native.next_event(30)
                    except queue.Empty: continue
                    if "id" in item and "method" in item: handle(item);continue
                    p=item.get("params") or {}
                    if p.get("threadId")!=tid: continue
                    if item.get("method")=="item/completed" and p.get("item",{}).get("type")=="agentMessage":
                        print("\nCarbon > "+printable(p["item"].get("text","")).strip(),flush=True)
                    if item.get("method")=="turn/completed" and p.get("turn",{}).get("id")==turn:
                        if p["turn"].get("status")!="completed":
                            print("Turn "+str(p["turn"].get("status"))+": "+printable((p["turn"].get("error") or {}).get("message","")).strip(),file=sys.stderr)
                        break
        finally:
            try:
                with db: db.execute("UPDATE chats SET live=0 WHERE id=?",(tid,))
            finally:
                lock.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state",type=Path,default=DEFAULT_STATE)
    sub=p.add_subparsers(dest="action")
    sub.add_parser("projects");sub.add_parser("chats")
    q=sub.add_parser("new");q.add_argument("project",nargs="?");q.add_argument("--title");q.add_argument("--brief",action="store_true")
    q=sub.add_parser("resume");q.add_argument("thread")
    q=sub.add_parser("scope");q.add_argument("project");q.add_argument("--repo",required=True);q.add_argument("--base");q.add_argument("--read",action="append",default=[]);q.add_argument("--write",action="append",default=[]);q.add_argument("--test-json");q.add_argument("--create",action="append",default=[])
    q=sub.add_parser("clear-scope");q.add_argument("project")
    args=p.parse_args();state=args.state.resolve(strict=True)
    os.umask(0o077)
    host=json.loads((state/"host.json").read_text())
    home=Path(host["codex_home"]);os.environ["CODEX_HOME"]=str(home);os.environ["CODEX_SQLITE_HOME"]=host["sqlite_home"]
    code=Path(host["provider_code"]).resolve(strict=True)
    projects=desktop_projects(home)
    with closing(connect(state)) as db:
        if args.action=="projects":
            for k,v in projects.items(): print(f"{k}  {printable(v['name'])}")
            return
        rows=db.execute("SELECT id,project,title FROM chats ORDER BY rowid DESC").fetchall()
        if args.action=="chats":
            for tid,proj,title in rows:
                if proj in projects: print(f"{tid}  {printable(projects[proj]['name'])}  {printable(title)}")
            return
        if args.action is None:
            args.project=resolve_project(projects,None)
            opts=[("", "Start a Carbon chat")]+[(t, name) for t,k,name in rows if k==args.project]
            args.thread=choose(opts,projects[args.project]["name"])
            args.action="resume" if args.thread else "new";args.title=None;args.brief=False
        if args.action in ("scope","clear-scope"):
            k=resolve_project(projects,args.project)
            with db:
                if args.action=="clear-scope": db.execute("DELETE FROM profiles WHERE project=?",(k,))
                else:
                    pr={"repo":str(Path(args.repo).expanduser().resolve(strict=True)),"base":str(Path(args.base or args.repo).expanduser().resolve(strict=True)),"read":args.read,"write":args.write,"create":args.create,"test":json.loads(args.test_json) if args.test_json else None}
                    verify(pr,projects[k]["roots"]);db.execute("INSERT OR REPLACE INTO profiles VALUES(?,?)",(k,json.dumps(pr)))
            print("Updated the scope for new Carbon chats in this project.")
            return
        session(args,state,code,home,db,projects)

if __name__=="__main__":
    try: main()
    except (KeyboardInterrupt,EOFError): print("\nClosed.")
    except (OSError,ValueError,RuntimeError,sqlite3.Error,queue.Empty) as error:
        print("Carbon Projects: "+printable(error),file=sys.stderr);sys.exit(1)
