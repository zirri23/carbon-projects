"""Verify the first-party local Mac delegation item against its authenticated native turn."""
import json
from pathlib import Path
import re
import sqlite3
import time
from xml.etree import ElementTree

import domain as d

NAMES={"create_thread","send_message_to_thread"}
MAX_TAIL=6*1024*1024

def envelope(value):
    d.guard(isinstance(value,str) and 0<len(value)<=60000 and not re.search(r"<!|<\?",value),"Invalid Mac task envelope")
    try: root=ElementTree.fromstring(value)
    except ElementTree.ParseError as exc:raise ValueError("Invalid Mac task envelope") from exc
    children=list(root)
    d.guard(root.tag=="codex_delegation" and not root.attrib and not (root.text or "").strip()
            and [c.tag for c in children]==["source_thread_id","input"]
            and all(not node.attrib and not list(node) and not (node.tail or "").strip() for node in children),"Invalid Mac task envelope shape")
    source=d.uuid_name(children[0].text or "")
    text=d.brief(children[1].text)
    d.guard("<codex_delegation" not in text.lower(),"Nested Mac task envelope")
    return source,text

def admission_error(path,tid,turn,item):
    # Inspect only the session header and current turn tail. Discard all unrelated contents.
    with path.open("rb") as stream:
        first=stream.readline(2_000_001)
        if len(first)>2_000_000:return "native_header_limit"
        meta=json.loads(first)
        if meta.get("type")!="session_meta" or meta["payload"].get("id")!=tid or meta["payload"].get("model_provider")!="carbon_mac":return "native_session_identity"
        offset=stream.tell()
        end=stream.seek(0,2)
        start=max(offset,end-MAX_TAIL)
        stream.seek(start)
        if start!=offset:stream.readline()
        trigger=None
        active=False
        events=[]
        for line in stream:
            if not line.endswith(b"\n"):continue
            record=json.loads(line)
            p=record.get("payload") or {}
            typ=p.get("type")
            if record.get("type")=="event_msg" and typ=="task_started":
                attr=p.get("turn_attribution") or {}
                active=p.get("turn_id")==turn and attr.get("turn_id")==turn
                trigger=attr.get("turn_trigger")
                events=[]
            elif active and record.get("type")=="event_msg" and typ in {"task_complete","turn_aborted","turn_completed"} and p.get("turn_id")==turn:
                active=False
            elif active and record.get("type")=="response_item" and typ=="function_call_output" and p.get("namespace")=="codex_app" and p.get("name") in NAMES:
                if (p.get("internal_chat_message_metadata_passthrough") or {}).get("turn_id")==turn:
                    events.append(p)
        # Only the latest operator-directed task can be released. Matching the exact event ID also disambiguates retries.
        if not active:return "native_turn_inactive"
        if not events:return "native_task_event_missing"
        expected=events[-1]
        triggers={"app_tool_create_thread"} if item["name"]=="create_thread" else {"app_tool_send_message","app_tool_send_message_to_thread"}
        if trigger not in triggers:return "native_trigger_mismatch"
        if not all(expected.get(k)==item.get(k) for k in ("type","id","namespace","name","output")):
            return "native_event_mismatch"
        return None

def active_item(path,tid,turn,item):
    return admission_error(path,tid,turn,item) is None

class AdmissionError(ValueError):
    def __init__(self,code):
        self.code=code
        super().__init__("Mac task does not match the active saved native event")

def diagnose(root,phase,error):
    """Single bounded operator diagnostic. User text, paths, account and chat identifiers are excluded."""
    codes={"native_header_limit","native_session_identity","native_turn_inactive","native_task_event_missing","native_trigger_mismatch","native_event_mismatch"}
    if phase not in {"membership","projection","coordinate"}:return
    if isinstance(error,AdmissionError) and error.code in codes:
        code=error.code
    elif isinstance(error,sqlite3.Error):
        code="local_registry"
    elif isinstance(error,OSError):
        code="local_io"
    else:
        code="boundary_validation"
    path=root/"last-admission-denial.json"
    try:
        with d.lock(root/"last-admission-denial.lock",wait=False):
            now=int(time.time())
            if path.is_file() and now-int(d.load(path)["at"])<2:return
            d.dump(path,{"at":now,"phase":phase,"code":code})
    except (OSError,ValueError,KeyError,TypeError):
        pass

def delegated(root,tid,turn,items,last_user):
    candidates=[(i,v) for i,v in enumerate(items) if i>last_user and isinstance(v,dict) and v.get("type")=="function_call_output"
                and v.get("namespace")=="codex_app" and v.get("name") in NAMES]
    if not candidates:return None
    i,item=candidates[-1]
    d.guard((root/"require-saved-project").is_file() and (root/"host.json").is_file() and turn,"Mac delegation requires its authenticated native chat and turn")
    d.uuid_name(tid);d.uuid_name(turn)
    value=item.get("id","")
    d.guard(isinstance(value,str) and value.startswith("fco_"),"Missing native Mac task identity")
    d.uuid_name(value[4:])
    source,text=envelope(item.get("output"))
    d.guard(source!=tid,"Mac delegation source cannot equal its destination")
    owner=d.load(root/"host.json")
    directory=Path(owner["codex_home"])/"sessions"
    db=sqlite3.connect((Path(owner["sqlite_home"])/"state_5.sqlite").as_uri()+"?mode=ro",uri=True,timeout=2)
    try:
        dest=db.execute("SELECT rollout_path,model_provider,archived,creator_user_id,creator_account_id,attached_thread_parent_id FROM threads WHERE id=?",(tid,)).fetchone()
        sender=db.execute("SELECT creator_user_id,creator_account_id FROM threads WHERE id=?",(source,)).fetchone()
    finally:db.close()
    d.guard(dest and sender and dest[1]=="carbon_mac" and not dest[2] and tuple(dest[3:5])==sender
            and (item["name"]!="create_thread" or dest[5] in (None,source)),"Mac delegation does not belong to this native conversation")
    path=Path(dest[0])
    d.guard(path.is_file() and not path.is_symlink() and path.resolve(strict=True).is_relative_to(directory.resolve(strict=True))
            and tid in path.name and path.suffix==".jsonl","Invalid saved Mac conversation identity")
    deadline=time.monotonic()+.8
    while True:
        why=admission_error(path,tid,turn,item)
        if why is None:break
        if time.monotonic()>=deadline:raise AdmissionError(why)
        time.sleep(.05)
    return text,value,i

def safe_links(text,binding,directory):
    # Google sees only projected files; rewrite only explicit local links under its isolated workspaces.
    from urllib.parse import unquote,urlsplit
    generated=[directory/"google",Path(binding["workspace"]),*directory.glob("child-*")]
    def replace(match):
        url=unquote(match[2].strip("<>"))
        p=urlsplit(url)
        if p.scheme not in ("","file") or p.netloc not in ("","localhost"):return match[0]
        path=Path(p.path)
        if not path.is_absolute():return match[0]
        for stage in generated:
            if not path.is_relative_to(stage):continue
            rel=str(path.relative_to(stage))
            if binding.get("repo") and rel in binding["original"]:
                target=Path(binding["repo"])/rel
                if target.resolve()==target and target.is_file():
                    return "["+match[1]+"](<"+str(target)+">)"
            return match[1]
        return match[0]
    return re.sub(r"\[([^\]\n]+)\]\((<[^>\n]+>|[^)\s]+)\)",replace,text)
