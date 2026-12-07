"""Deterministic native controls. These messages and their results stay on the Mac."""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import time

import auto_admit
import domain as d
import desktop_input

HELP=("Type **Carbon status** for routing and recent model receipts. A fresh projectless chat can reason over your text. For ordinary project work, describe the change and Carbon can find the files. "
      "Type **Open Standard Codex** for a separate native chat with signed-in tools. Click its link, do the host-only work there, "
      "and return here with the result. Type **Find Standard chats** or **Find Standard chats camera** to find existing chats. "
      "Type **Continue in Carbon** followed by a Standard chat title or ID to open a separate Carbon continuation from this project or projectless scope. Opening a chat sends no message and runs no model. Type **Restore Standard default** to review a change to the Mac’s new-chat default.")
def command(text):
    if not isinstance(text,str):return None
    text=text.strip()
    if not text:return None
    if "\n" in text or len(text)>175:
        return ("usage","") if text.casefold().startswith(("continue in carbon","find standard chats","open standard chat","confirm restore standard default")) else None
    lookup={"carbon help":"help","carbon status":"status","carbon settings":"settings","open standard codex":"handoff","find standard chats":"search","restore standard default":"restore","confirm restore standard default":"confirm"}
    if text.casefold() in lookup:return lookup[text.casefold()],""
    choice=re.fullmatch(r"Continue in Carbon(?: (.{1,150}))?",text,re.I)
    if choice:return "continue",(choice[1] or "").strip()
    match=re.fullmatch(r"Find Standard chats (.{1,125})",text,re.I)
    if match:return "search",match[1].strip()
    match=re.fullmatch(r"Open Standard chat ([0-9a-f-]{36})",text,re.I)
    if match:
        try:return "open",d.uuid_name(match[1].lower())
        except ValueError:return None
    if text.casefold().startswith(("open standard chat ","find standard chats ")):return "usage",""
    return None

def candidate(items):
    # Native results and previous messages must not be able to invoke a local control.
    if not isinstance(items,list) or not items:return None
    last=items[-1]
    if not isinstance(last,dict):return None
    if last.get("type")=="function_call_output" and last.get("namespace")=="codex_app" and last.get("name") in desktop_input.NAMES:
        try:_,text=desktop_input.envelope(last.get("output"))
        except (ValueError,TypeError):return None
        if command(text):return text,("type_directly","")
    if last.get("role")!="user":return None
    parts=last.get("content")
    if not isinstance(parts,list) or len(parts)!=1 or not isinstance(parts[0],dict):return None
    if parts[0].get("type") not in ("input_text","text"):return None
    text=parts[0].get("text")
    decoded=command(text)
    if decoded:return text,decoded
    return None

def saved_row(state,tid):
    home=d.load(state/"host.json")
    native=Path(home["sqlite_home"])/"state_5.sqlite"
    with auto_admit.readonly(native) as db:
        row=db.execute("SELECT rollout_path,model_provider,archived,project_id,cwd,creator_account_id FROM threads WHERE id=?",(tid,)).fetchone()
    d.guard(row and row[1]=="carbon_mac" and not row[2],"This local action requires the active Carbon chat.")
    return home,row

def authentic(state,tid,key,text):
    d.uuid_name(key)
    home,row=saved_row(state,tid)
    path=Path(row[0])
    sessions=Path(home["codex_home"])/"sessions"
    d.guard(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(sessions.resolve()) and tid in path.name,
            "The active native user message could not be verified.")
    until=time.monotonic()+1
    while True:
        matched=False;active=False
        with path.open("rb") as file:
            header=json.loads(file.readline(2_000_001))
            d.guard(header.get("type")=="session_meta" and header["payload"].get("id")==tid and header["payload"].get("model_provider")=="carbon_mac",
                    "The active native chat could not be verified.")
            offset=file.tell();end=file.seek(0,2);start=max(offset,end-desktop_input.MAX_TAIL)
            file.seek(start)
            if start!=offset:file.readline()
            for line in file:
                if not line.endswith(b"\n"):continue
                frame=json.loads(line)
                p=frame.get("payload") or {}
                if frame.get("type")=="event_msg" and p.get("type")=="task_started":
                    active=p.get("turn_id")==key;matched=False
                elif active and frame.get("type")=="event_msg" and p.get("type") in ("task_complete","turn_aborted","turn_completed"):
                    active=False
                elif active and frame.get("type")=="response_item" and p.get("type")=="message" and p.get("role")=="user":
                    m=p.get("internal_chat_message_metadata_passthrough") or {}
                    meta=m.get("content_item_metadata") or []
                    if m.get("turn_id")==key and m.get("content_item_kinds")==["user.text"] and len(meta)==1 and (meta[0].get("provenance") or {}).get("type")=="user":
                        c=p.get("content") or []
                        matched=len(c)==1 and c[0].get("type")=="input_text" and c[0].get("text")==text
        if active and matched:return home,row
        if time.monotonic()>=until:raise ValueError("Type the command directly into this Codex chat to confirm the local action.")
        time.sleep(.05)

def native_host(state,home):
    host=Path(__file__).resolve().parent.parent/"host"
    d.guard((host/"standard.py").is_file() and not (host/"standard.py").is_symlink(),"The paired native Standard Codex host is unavailable.")
    if str(host) not in sys.path:sys.path.append(str(host))
    import standard
    from mac_native import Native
    d.guard(Path(standard.__file__).resolve().parent==host,"The paired native Standard Codex host did not match.")
    actual,db,_=standard.paths(state)
    d.guard(actual.resolve()==Path(home["codex_home"]).resolve() and db.resolve()==Path(home["sqlite_home"]).resolve(),"The native host belongs to another profile.")
    env={**os.environ,"CODEX_HOME":str(actual),"CODEX_SQLITE_HOME":str(db)}
    return standard,Native(actual,env)

def account_scope(client,creator):
    sessions=client.call("accountSession/list",{"refreshWorkspaceMetadata":False})
    sid=sessions.get("activeSessionId")
    active=[s for s in sessions.get("sessions",[]) if s.get("sessionId")==sid and s.get("isActive")]
    if not sid and not active:
        # Isolated unsigned local hosts can open a blank standard chat; no signed-in history is assumed.
        d.guard(creator is None and client.call("account/read",{"refreshToken":False}).get("account") is None,
                "The current native account could not be matched.")
        return "local-unsigned"
    d.guard(len(active)==1,"The current native account could not be matched.")
    who=active[0].get("selectedWorkspaceAccountId")
    user=active[0].get("userId")
    d.guard(who and user and (not creator or creator in (who,user)),"The current native account no longer matches this chat.")
    return hashlib.sha256(json.dumps([user,who]).encode()).hexdigest()

def project_facts(state,tid,row):
    desktop=Path(d.load(state/"host.json")["codex_home"])/".codex-global-state.sqlite"
    if not desktop.exists() and not row[3]:return None
    return auto_admit.facts(state,tid)

def project(state,tid,row):
    facts=project_facts(state,tid,row)
    if facts:return facts["project"],facts["root"],facts["native"]
    d.guard(not row[3],"The original project is no longer available in this account.")
    owner=d.load(state/"host.json");db=Path(owner["codex_home"])/".codex-global-state.sqlite"
    if not db.exists():return None,None,None
    with auto_admit.readonly(db) as con:
        found=con.execute("SELECT value FROM settings WHERE scope='global' AND key='thread-project-assignments'").fetchone()
    d.guard(not found or tid not in json.loads(found[0]),"The original project assignment has changed.")
    return None,None,None

def link(tid,label):
    tid=d.uuid_name(tid)
    title=re.sub(r"[\x00-\x1f\x7f]"," ",label).replace("\\","\\\\").replace("[","\\[").replace("]","\\]").strip()[:140]
    return "["+(title or "Standard Codex chat")+"](codex://threads/"+tid+")"

def handoff(state,tid,row,which,identity,standard,client):
    home=d.load(state/"host.json");dbpath=Path(home["sqlite_home"])/"state_5.sqlite"
    project_id,cwd,native_id=which
    owner=state/"native-controls";owner.mkdir(mode=0o700,exist_ok=True)
    scope=hashlib.sha256(json.dumps([tid,project_id,cwd,identity]).encode()).hexdigest()
    rec=owner/(scope+".json")
    with d.lock(owner/(scope+".lock")):
        old=d.load(rec) if rec.exists() else None
        tag=old["tag"] if old else "carbon_handoff_"+secrets.token_hex(16)
        def locate():
            with auto_admit.readonly(dbpath) as con:
                rows=con.execute("SELECT id,archived,model_provider,project_id,cwd,creator_account_id FROM threads WHERE thread_source=?",(tag,)).fetchall()
            d.guard(len(rows)<=1,"The native handoff needs a local review.")
            if not rows:return None
            r=rows[0]
            d.guard(not r[1] and r[2]=="openai" and (not native_id or native_id==r[3]) and
                    (not cwd or Path(r[4]).resolve()==Path(cwd)) and account_scope(client,r[5])==identity,
                    "The previous Standard Codex chat was archived, moved or changed account.")
            read=client.call("thread/read",{"threadId":r[0],"includeTurns":False})["thread"]
            d.guard(read.get("id")==r[0] and read.get("modelProvider")=="openai","Unable to verify the native Standard chat.")
            if not cwd:d.guard(Path(r[4]).is_relative_to(state/"standard-workspaces") and not r[3],"The projectless handoff changed workspace.")
            return r[0]
        dest=locate() if old else None
        if not dest:
            d.guard(not old or old.get("state")=="retryable","A prior Standard chat creation was interrupted. Use Find Standard chats before trying to start another.")
            d.dump(rec,{"tag":tag,"state":"starting"})
            try:
                result=standard.standard(state,"standard-new",{"title":"Standard Codex","project":project_id,"root":cwd,"handoff_source":tag})
            except Exception:
                # The paired host closes its specific native writer before returning. A failed
                # closed attempt with no tagged row may be retried by the operator.
                if locate() is None:d.dump(rec,{"tag":tag,"state":"retryable"})
                raise
            dest=locate()
            d.guard(dest==result.get("thread") and dest,"The new native chat could not be verified. Re-enter this command to recover the existing chat.")
        d.dump(rec,{"tag":tag,"thread":dest,"state":"ready"})
    return link(dest,"Open your Standard Codex chat")+". Type the request there, then return here with the result. No message or project history was copied."

def restore(state,tid,mode,identity,row,home):
    project_id,_,_=project(state,tid,row)
    d.guard(project_id and not (state/"chats"/tid/"revoked").exists(),"Changing defaults requires an active saved project.")
    import default_switch
    record=default_switch.LOCAL/"defaults-recovery.json"
    if not record.is_file():return "There is no saved Carbon default transaction to restore."
    signed=d.load(record)
    d.guard(Path(signed["home"]).resolve()==Path(home["codex_home"]).resolve() and
            Path(signed["sqlite_home"]).resolve()==Path(home["sqlite_home"]).resolve() and
            Path(signed["state"]).resolve()==state.resolve(),"The default settings belong to another Mac profile.")
    if signed.get("phase") in ("restored","restored-offline"):return "The previous Codex default is already active."
    d.guard(signed.get("phase")=="active","An earlier default change needs a local review.")
    ctl=state/"native-controls";ctl.mkdir(mode=0o700,exist_ok=True)
    path=ctl/(tid+"-restore.json")
    with d.lock(ctl/(tid+"-restore.lock")):
        fingerprint=hashlib.sha256(record.read_bytes()).hexdigest()
        if mode=="restore":
            d.dump(path,dict(account=identity,project=project_id,receipt=fingerprint,expires=time.time()+300))
            return "This restores your previous Mac provider and model for future new chats. Existing Carbon chats keep their current provider. To apply the change, type **Confirm restore Standard default** here within five minutes."
        prior=d.load(path) if path.is_file() else {}
        d.guard(prior.get("account")==identity and prior.get("project")==project_id and prior.get("receipt")==fingerprint and prior.get("expires",0)>time.time(),
                "Type Restore Standard default first to review the current settings.")
        notice=default_switch.switch(False,state)
        path.unlink(missing_ok=True)
        return notice

def last_work(directory):
    path=directory/"evidence.json"
    if not path.is_file():return "No recorded Carbon work yet."
    evidence=d.load(path)
    calls=evidence.get("google_calls",[])
    native=[r for r in evidence.get("native_requests",[]) if r.get("finished") and r.get("turn")]
    if not calls or not native:return "No completed native work with a Google receipt yet."
    for latest in reversed(native):
        bounds=[r for r in native if r["turn"]==latest["turn"]]
        start=min(r["started"] for r in bounds);end=max(r["finished"] for r in bounds)
        actual=[c for c in calls if start<=c.get("started",0)<=end and c.get("finished")]
        if actual:break
    else:return "No completed native work with a Google receipt yet."
    lines=[f"Last recorded turn: {latest['status']}, {max(0,round(end-start))} seconds elapsed."]
    for role,label in [("root_worker","Carbon coordinator/worker"),("read_only_child","Carbon read-only child")]:
        data=[c for c in actual if c.get("role")==role]
        if not data:continue
        succeeded=sum(c.get("provider_status")=="SUCCESS" and c.get("model")==d.MODEL for c in data)
        counted=[c["usage_delta"]["total_tokens"] for c in data if isinstance(c.get("usage_delta",{}).get("total_tokens"),int)]
        tokens=(f"{sum(counted):,} reported Google tokens" if counted else "Google tokens unreported")
        if counted and len(counted)!=len(data):tokens+=" (partial)"
        lines.append(f"{label}: {succeeded}/{len(data)} successful calls, {tokens}.")
    receipt=[r for r in evidence.get("integrations",[]) if start<=r.get("time",0)<=end]
    if receipt:
        status=receipt[-1].get("status")
        outcomes={"verified":"Applied and independently tested on the Mac.","applied_unverified":"Applied on the Mac; project tests remain outstanding.","patch_exported":"Patch exported for local review.","test_failed":"Independent test failed; the change was not applied."}
        lines.append(outcomes.get(status,"A local integration receipt is available."))
    return "\n\n".join(lines)

def continuation_scope(state,tid,owner,row):
    import projectless
    _,client=native_host(state,owner)
    with closing(client):account=account_scope(client,row[5])
    facts=auto_admit.facts(state,tid)
    if facts:
        source=["project",facts["project"],facts["native"],facts["root"]]
    else:
        bare=projectless.identity(state,tid)
        d.guard(bare,"The current continuation scope could not be verified.")
        source=["projectless",bare["cwd"],bare["creator"]]
    return hashlib.sha256(json.dumps([tid,account,source]).encode()).hexdigest()

def continue_chat(state,tid,selector,owner,row):
    import continuation_context
    controller=continuation_context.host()
    folder=state/"native-controls";folder.mkdir(mode=0o700,exist_ok=True)
    ledger=folder/(tid+"-continuation-choices.json")
    with d.lock(folder/(tid+"-continuation-choices.lock")):
        if selector.isdecimal():
            options=d.load(ledger) if ledger.is_file() else {}
            ids=options.get("ids",[])
            if not (re.fullmatch(r"[1-9][0-9]?",selector) and len(ids)>=int(selector) and
                    options.get("scope")==continuation_scope(state,tid,owner,row)):
                return "Type **Continue in Carbon** to see the current numbered originals in this chat."
            selector=d.uuid_name(ids[int(selector)-1])
        # The host rechecks current signed-in identity, source, project, and completion even for a numbered selection.
        found=controller.prepare(state,tid,selector)
        if found.get("status")=="ready":
            note=" A newer or interrupted turn was excluded; the original can continue independently." if found.get("later_turn_excluded") else ""
            return (link(found["target"],"Open the Carbon continuation")+
                    ". Type your next question there. It will carry eligible text from the completed checkpoint. The original chat keeps its provider and history."+note)
        if found.get("status")=="choose":
            choices=found.get("choices",[])[:12]
            scope_key=continuation_scope(state,tid,owner,row)
            d.dump(ledger,{"scope":scope_key,"ids":[d.uuid_name(item["id"]) for item in choices]})
            lines=[str(i)+". "+link(c["id"],"Open original: "+c["title"]) for i,c in enumerate(choices,1)]
            return "Reply **Continue in Carbon** followed by a number to continue one of these originals.\n\n"+"\n".join(lines)
        return found.get("reason") or "No eligible Standard chat matches that title or ID in this project or projectless scope."

def route(state,tid,key,text,request):
    mode,value=request
    if mode=="type_directly":return "Type the command directly here in Codex. Opening a chat or changing defaults requires your own message."
    try:
        owner,row=authentic(state,tid,key,text)
        if mode in ("help","usage"):return HELP
        if mode in ("status","settings"):
            folder=state/"chats"/tid
            bound=folder/"binding.json"
            config=auto_admit.configuration(state)
            can_use=bool(project_facts(state,tid,row))
            eligible=can_use and not (folder/"revoked").exists()
            active=eligible and bound.exists() and not d.load(bound).get("revoked")
            text_bound=(folder/"projectless-text.json").is_file() and not (folder/"revoked").exists()
            if text_bound:
                import projectless
                projectless.recheck(state,tid,account=True)
            text_eligible=False
            if not can_use and not text_bound:
                import projectless
                if projectless.available(state,tid):
                    text_eligible=bool(projectless.signed(state,tid))
            route="Projectless, text only" if text_bound or text_eligible else "Bound to this saved project" if active else ("Eligible new saved project" if eligible and config.get("enabled") else "No active saved project binding")
            if mode=="settings":
                return f"Automatic Carbon routing for new saved-project chats is **{'on' if config.get('enabled') else 'off'}**. Type **Restore Standard default** here to review a change. Existing chats keep their provider."
            return f"Carbon model: **{d.MODEL}**. This chat: **{route}**. Automatic new-project routing: **{'on' if config.get('enabled') else 'off'}**. Type **Carbon help** for the available commands.\n\n"+last_work(folder)
        if mode=="continue":return continue_chat(state,tid,value,owner,row)
        standard,client=native_host(state,owner)
        with closing(client):
            identity=account_scope(client,row[5])
            if mode in ("restore","confirm"):return restore(state,tid,mode,identity,row,owner)
            if mode=="handoff":return handoff(state,tid,row,project(state,tid,row),identity,standard,client)
            if mode=="open":
                result=standard.standard(state,"standard-open",{"thread":value})
                return link(result["thread"],"Open this Standard Codex chat")
            found=standard.standard(state,"standard-list",{"search":value})["chats"]
            if not found:return "No matching Standard chats were found in this account. Type **Open Standard Codex** to open a blank chat."
            return "Standard chats in this account\n\n"+"\n".join("- "+link(r["id"],r["title"]) for r in found[:12])
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,sqlite3.Error) as e:
        # Never expose native configuration, account identifiers, full titles or argv in a failed response.
        safe={"The original project is no longer available in this account.","The original project assignment has changed.",
              "The previous Standard Codex chat was archived, moved or changed account.",
              "Type the command directly into this Codex chat to confirm the local action.",
              "A prior Standard chat creation was interrupted. Use Find Standard chats before trying to start another.",
              "The previous standard model is not currently available in the account's picker.","The current native account no longer matches this chat.","Type Restore Standard default first to review the current settings.","Changing defaults requires an active saved project.","Your provider defaults changed independently. No settings were overwritten."}
        return str(e) if str(e) in safe else "The Mac could not verify this native Codex action. Type **Carbon help** for the local commands. No model request was made."
