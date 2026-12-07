"""Text-only routing for a positively identified, signed-in native projectless chat."""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import sqlite3
import time

import auto_admit
import domain as d
import inchat_control

GUIDE="""You are Gemini 4 Carbon High in a text-only Mac chat. Answer the user's visible text. Keep using this conversation on follow-ups. You may choose delegate with a standalone read-only reasoning task and empty paths if useful, then use that child's actual result. You have no files, tools, connected services, browser or device access. Do not claim to read the computer or perform a signed-in action. Use host_action for work requiring those capabilities. Choose answer, delegate or host_action with empty paths/files and submit the JSON result with the built-in finish tool."""
NO_SOURCE="This projectless chat can reason over your text. Open a saved project chat for source access or type **Open Standard Codex** for signed-in tools."

def activate(state):
    marker=state/"projectless-activation.json"
    with d.lock(state/"projectless-activation.lock"):
        if not marker.exists():d.dump(marker,{"since_ms":time.time_ns()//1_000_000})

def identity(state,tid,provider="carbon_mac"):
    """Consult local native metadata only. A lack of saved-project evidence is insufficient."""
    owner=d.load(state/"host.json");home=Path(owner["codex_home"])
    with auto_admit.readonly(Path(owner["sqlite_home"])/"state_5.sqlite") as db:
        row=db.execute("SELECT project_id,model_provider,cwd,archived,created_at_ms,model,creator_account_id,source,rollout_path,thread_source FROM threads WHERE id=?",(tid,)).fetchone()
    if (provider not in ("carbon_mac","openai") or not row or row[0] or row[1]!=provider or row[3] or (provider=="carbon_mac" and row[5] not in (None,d.MODEL)) or not row[6]
            or row[7] not in ("vscode","cli","exec") or not isinstance(row[4],int) or not row[8]):return None
    cwd=Path(row[2]);rollout=Path(row[8])
    if (not cwd.is_absolute() or ".chatgpt-projects" in cwd.parts or not rollout.is_file() or rollout.resolve()!=rollout or
            not rollout.is_relative_to((home/"sessions").resolve()) or tid not in rollout.name):return None
    with auto_admit.readonly(home/".codex-global-state.sqlite") as ui:
        keys={key:json.loads(value) for key,value in ui.execute("SELECT key,value FROM settings WHERE scope='global' AND key IN ('projectless-thread-ids','thread-project-assignments','thread-project-membership-host-ids')")}
    if (tid in keys.get("thread-project-assignments",{}) or
            keys.get("thread-project-membership-host-ids",{}).get(tid) not in (None,"local","local:"+str(home))):return None
    if tid not in keys.get("projectless-thread-ids",[]):
        # A deliberately created native projectless fork may precede the Desktop UI's
        # membership refresh. Its signed source must still have a genuine projectless marker.
        if provider!="carbon_mac":return None
        record=state/"continuations"/(tid+".json")
        if not record.is_file():return None
        tag=d.load(record)
        if (tag.get("projectless") is not True or tag.get("thread")!=tid or tag.get("source_provider")!="openai" or
                row[9]!=tag.get("tag") or row[2]!=tag.get("source_cwd") or not identity(state,d.uuid_name(tag["source"]),"openai")):return None
    return {"cwd":str(cwd),"source":row[7],"created_ms":row[4],"creator":hashlib.sha256(row[6].encode()).hexdigest()}

def signed(state,tid):
    import continuation_context as continuation
    if continuation.registered(state,tid):
        rec=continuation.verified(state,tid)
        d.guard(rec["projectless"],"A saved-project continuation cannot become projectless")
    owner,row=inchat_control.saved_row(state,tid)
    d.guard(row[5],"The native account for this chat could not be verified")
    _,native=inchat_control.native_host(state,owner)
    with closing(native):value=inchat_control.account_scope(native,row[5])
    d.guard(value!="local-unsigned","Projectless reasoning requires a signed-in local account")
    return value

def available(state,tid):
    marker=state/"projectless-activation.json"
    if not marker.is_file():return False
    cfg=auto_admit.configuration(state)
    facts=identity(state,tid)
    if not facts:return False
    import continuation_context
    if continuation_context.registered(state,tid):
        return continuation_context.verified(state,tid)["projectless"] is True
    return cfg["enabled"] and facts["created_ms"]>=max(cfg["since_ms"],d.load(marker)["since_ms"])

def recheck(state,tid,*,account=False):
    directory=state/"chats"/tid
    origin=d.load(directory/"projectless-text.json")
    d.guard(not (directory/"revoked").exists() and identity(state,tid)==origin["identity"],"Projectless chat membership or account changed")
    if account:d.guard(signed(state,tid)==origin["account"],"The signed-in native account changed")
    cfg=directory/"binding.json"
    if cfg.exists():
        b=d.load(cfg)
        d.guard(not b.get("revoked") and not any(b.get(k) for k in ("repo","identity","revision","read","write","create","original","test","discover")),
                "Projectless text cannot be combined with a project file scope")
    d.guard(not any((directory/f).exists() for f in ("project-discovery.json","user-named-scope.json")),"Projectless text cannot inherit a source profile")

def release(state,tid,turn,items):
    directory=state/"chats"/tid
    d.guard(isinstance(items,list) and items and items[-1].get("role")=="user","Type the request as a standalone user message")
    raw=items[-1].get("content")
    d.guard(isinstance(raw,list) and len(raw)==1 and raw[0].get("type") in ("input_text","text"),"Projectless Carbon supports standalone text")
    original=raw[0].get("text")
    text=d.brief(original)
    inchat_control.authentic(state,tid,turn,original)
    with d.lock(state/"appwide.lock"):
        marker=directory/"projectless-text.json"
        if not marker.exists():
            d.guard(available(state,tid) and not (directory/"binding.json").exists() and not (directory/"revoked").exists(),"This chat is ineligible for fresh projectless routing")
            owner=signed(state,tid)
            facts=identity(state,tid);d.guard(facts,"Projectless membership changed")
            with auto_admit.readonly(state/"launcher.sqlite") as db:
                d.guard(not db.execute("SELECT 1 FROM chats WHERE id=?",(tid,)).fetchone(),"Previously project-bound chat cannot become projectless")
            directory.mkdir(mode=0o700,parents=True,exist_ok=True)
            d.dump(marker,{"identity":facts,"account":owner})
        else:recheck(state,tid,account=True)
        if not (directory/"binding.json").is_file():d.bind(state,tid,None,None,[],[],None)
        recheck(state,tid)
    return text,len([i for i in items if isinstance(i,dict) and i.get("role")=="user"]),len(items)-1
