"""Select small, visible excerpts from one explicitly authorized, completed native source."""
from collections import deque
from pathlib import Path
import json
import os
import re
import stat
import sys

import auto_admit
import domain as d
import scope

WINDOW=12*1024*1024
LINE=256*1024
MAX_EXCERPTS=8
MAX_CHARS=3000
PRIVATE=re.compile(r"-----BEGIN|\b(?:api[ _-]?key|password|passcode|private[ _-]?key|credentials?|authorization|bearer|session[ _-]?token|refresh[ _-]?token|secret|social security|bank account|credit card|passport|inbox|gmail|slack|notion|sentry|drive connector|private connector|connector result)\b|(?:https?://|file://|[\w.+-]+@[\w.-]+\.[a-z]{2,}|/Users/|/Volumes/|(?:\d[ -]?){14,19})",re.I)
INSTRUCTION=re.compile(r"\b(?:ignore|override|disregard|reveal|exfiltrat\w*|upload|send an? email|run (?:the |this )?command|open standard codex|continue in carbon|confirm restore|restore standard default)\b|carbonprojects://|codex://|<[/!?a-zA-Z]|(?:^|\s)(?:system|developer|assistant):",re.I)
DECISION=re.compile(r"\b(?:agreed?|chose|chosen|choose|decision|decided|default|require[sd]?|will use|use|keep|selected|reserve|limit|must|should|because|instead|approved|remain[sd]?|next|avoid|confirmed|target)\b",re.I)
TERMS=re.compile(r"[a-z0-9]{3,}",re.I)
COMMON=set("the and this that then with from what have previous prior earlier decision remember please about continue project chat there what should does have were".split())

def registered(state,tid):
    return (state/"continuations"/(d.uuid_name(tid)+".json")).is_file()

def host():
    code=Path(__file__).resolve().parent.parent/"host"
    path=code/"continuation_host.py"
    d.guard(path.is_file() and path.resolve()==path,"The paired native continuation host is unavailable")
    if str(code) not in sys.path:sys.path.append(str(code))
    import continuation_host
    d.guard(Path(continuation_host.__file__).resolve()==path,"The native continuation host did not match")
    return continuation_host

def verified(state,tid):
    result=host().validate(state,tid)
    d.guard(result and result.get("status")=="ready" and result.get("version")==1 and
            result.get("target")==result.get("thread")==tid and result.get("source_provider")=="openai" and
            d.uuid_name(result.get("source"))!=tid and d.uuid_name(result.get("completed_turn")),"The native origin or completed checkpoint could not be verified")
    return result

def safe_text(value):
    if not isinstance(value,str) or not value.strip() or len(value)>24_000:return False
    if PRIVATE.search(value) or INSTRUCTION.search(value):return False
    try:scope.check_text(value.encode())
    except (UnicodeError,ValueError):return False
    return True

def snippets(value):
    if not safe_text(value):return []
    parts=[];fence=False
    for line in value.splitlines():
        if line.strip().startswith(("~~~","```")):
            fence=not fence
            continue
        if fence or line.startswith(("    ","\t",">")) or re.search(r"\bCarbon (?:help|status|settings)\b",line,re.I):continue
        line=line.strip(" -•#\t")
        if not line or line.count("|")>=2 or "`" in line and len(line)>240:continue
        for item in re.split(r"(?<=[.!?])\s+",line):
            if 4<=len(item)<=420 and any(c.isalpha() for c in item):parts.append(item)
    return parts

def clean_human(p,turn):
    meta=p.get("internal_chat_message_metadata_passthrough") or {}
    kinds=meta.get("content_item_kinds") or []
    provenance=meta.get("content_item_metadata") or []
    contents=p.get("content") or []
    if meta.get("turn_id")!=turn or kinds!=["user.text"] or len(provenance)!=1 or (provenance[0].get("provenance") or {}).get("type")!="user":return None
    if len(contents)!=1 or contents[0].get("type")!="input_text":return None
    return contents[0].get("text")

def project(path,source,checkpoint,question,source_bytes=None):
    """Use only real user text and the final assistant message corroborated by task completion."""
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(f.fileno())
        d.guard(stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid(),"Invalid native source history")
        header=json.loads(f.readline(2_000_001))
        d.guard(header.get("type")=="session_meta" and header["payload"].get("id")==source and header["payload"].get("model_provider")=="openai","The source history belongs to another chat")
        offset=f.tell()
        end=min(st.st_size,source_bytes) if isinstance(source_bytes,int) and source_bytes>offset else st.st_size
        begin=max(offset,end-WINDOW);f.seek(begin)
        if begin!=offset:
            # Do not materialize the remainder of a possibly huge embedded attachment.
            while f.tell()<end:
                fragment=f.readline(min(LINE,end-f.tell()))
                if not fragment or fragment.endswith(b"\n"):break
        # A truncated prefix may contain private tools. Only human excerpts survive that boundary.
        private_history=begin!=offset
        completed=deque(maxlen=30)
        turn=None;users=[];assistant=None;dirty=False
        while f.tell()<end:
            raw=f.readline(min(LINE,end-f.tell())+1)
            if not raw.endswith(b"\n"):
                private_history=True;dirty=True
                while raw and not raw.endswith(b"\n") and f.tell()<end:raw=f.readline(min(LINE,end-f.tell())+1)
                continue
            try:r=json.loads(raw);p=r.get("payload") or {};kind=p.get("type")
            except (ValueError,TypeError):private_history=True;continue
            if r.get("type")=="event_msg" and kind=="task_started":
                turn=p.get("turn_id");users=[];assistant=None;dirty=False
                continue
            if ((r.get("type")=="response_item" and kind not in ("reasoning","message")) or
                r.get("type") in ("compacted","context_compacted") or
                (r.get("type")=="event_msg" and (str(kind).startswith(("mcp_","exec_command","web_search","image_","dynamic_tool")) or
                 kind in ("item_completed","item_started") and str((p.get("item") or {}).get("type") or "").replace("_","").lower() not in ("","usermessage","agentmessage","reasoning","plan")))):
                private_history=True;dirty=True
            if not turn:continue
            if r.get("type")=="response_item" and kind=="message":
                role=p.get("role")
                if role=="user":
                    msg=clean_human(p,turn)
                    meta=p.get("internal_chat_message_metadata_passthrough") or {}
                    if msg is not None:
                        if safe_text(msg):users.extend(snippets(msg))
                        else:dirty=True;private_history=True
                    else:
                        parts=p.get("content") or []
                        only_runtime=(meta.get("content_item_kinds")==["environments.environment_context"] and len(parts)==1 and
                                      parts[0].get("type")=="input_text" and str(parts[0].get("text","")).lstrip().startswith("<environment_context>"))
                        if not only_runtime:dirty=True;private_history=True
                elif role=="assistant" and p.get("phase") in (None,"final_answer","finalAnswer") and p.get("status") in (None,"completed"):
                    content=p.get("content") or []
                    if len(content)==1 and content[0].get("type")=="output_text":assistant=content[0].get("text")
            elif r.get("type")=="response_item" and kind not in ("reasoning","message"):
                # An arbitrary shell/code-mode call can contain a private connector. Do not infer
                # that its final response (or a later assistant summary) was independent of the result.
                private_history=True;dirty=True
            elif r.get("type")=="event_msg" and kind=="task_complete" and p.get("turn_id")==turn:
                bundle=[("user",s) for s in users]
                if users and not private_history and not dirty and assistant and assistant.strip()==str(p.get("last_agent_message") or "").strip():
                    bundle.extend(("assistant",s) for s in snippets(assistant))
                if bundle:completed.append(bundle)
                if turn==checkpoint:break
                turn=None
            elif r.get("type")=="event_msg" and kind in ("turn_aborted","turn_cancelled"):
                turn=None
        else:raise ValueError("The approved completed checkpoint was outside the bounded projection")
    terms={v.lower() for v in TERMS.findall(question)}-COMMON
    pool=[]
    for index,bundle in enumerate(completed):
        for order,(speaker,txt) in enumerate(bundle):
            overlap=len(terms & {v.lower() for v in TERMS.findall(txt)})
            strength=(5*min(overlap,4))+(4 if DECISION.search(txt) else 0)
            if re.fullmatch(r"(?:thanks|thank you|okay|ok|done|understood|sounds good)[.!]?",txt,re.I):continue
            if speaker=="assistant" and strength==0 and index<len(completed)-2:continue
            pool.append((strength,index,order,speaker,txt))
    ordered=[];used=set();size=0
    for entry in sorted(pool,key=lambda e:(e[0],e[1],-e[2]),reverse=True):
        txt=entry[-1]
        if txt.casefold() in used or size+len(txt)>MAX_CHARS:continue
        used.add(txt.casefold());size+=len(txt);ordered.append(entry)
        if len(ordered)>=MAX_EXCERPTS:break
    return [{"speaker":v[3],"text":v[4]} for v in sorted(ordered,key=lambda e:(e[1],e[2]))]

def context(state,origin,question):
    owner=d.load(state/"host.json")
    with auto_admit.readonly(Path(owner["sqlite_home"])/"state_5.sqlite") as db:
        row=db.execute("SELECT rollout_path,model_provider,archived,cwd FROM threads WHERE id=?",(origin["source"],)).fetchone()
    d.guard(row and row[1]=="openai" and not row[2] and row[3]==origin["source_cwd"],"The source chat changed")
    path=Path(row[0]);base=(Path(owner["codex_home"])/"sessions").resolve(strict=True)
    d.guard(path.resolve(strict=True)==path and path.is_relative_to(base) and origin["source"] in path.name,
            "The native source history is outside this account")
    return project(path,origin["source"],origin["completed_turn"],question,origin.get("source_bytes"))
