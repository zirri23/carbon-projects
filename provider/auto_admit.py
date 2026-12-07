"""Lazy first-turn admission for the explicitly enabled native Mac New Chat setting."""
from contextlib import closing
import json
import fnmatch
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import time

from catalog import desktop_projects
import domain as d
import scope
from launch_scope import verify

STANDARD="Type **Open Standard Codex** here for a native Standard chat"
UNKNOWN="This chat has no verified saved Mac project and working folder."
STALE="This Carbon chat's saved project, working folder or authorization has changed."
LEGACY="This chat predates automatic Carbon routing. Its earlier messages stay with its existing chat."
DISABLED="Automatic admission is off for new Carbon chats."
PROFILE="The saved project’s coding profile needs a local review before its files can be released."

def readonly(path):
    return closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=1))

def configuration(root):
    marker=root/"appwide.json"
    return d.load(marker) if marker.is_file() else {"enabled":False,"since_ms":0}

def switch(root,enabled):
    d.guard((root/"require-saved-project").is_file() and (root/"host.json").is_file() and (root/"launcher.sqlite").is_file(),
            "The app-wide option requires the installed saved-project membership service")
    with d.lock(root/"appwide.lock"):
        old=configuration(root)
        if bool(old["enabled"])==enabled:
            return old
        if enabled:
            with closing(sqlite3.connect(root/"launcher.sqlite",timeout=3)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS automatic_chats
                          (id TEXT PRIMARY KEY, since_ms INTEGER NOT NULL, project TEXT NOT NULL, root TEXT NOT NULL, native_project TEXT)""")
        new={"enabled":enabled,"since_ms":time.time_ns()//1_000_000 if enabled else old["since_ms"]}
        d.dump(root/"appwide.json",new)
        return new

def facts(root,tid,provider="carbon_mac"):
    owner=d.load(root/"host.json")
    home=Path(owner["codex_home"])
    with readonly(Path(owner["sqlite_home"])/"state_5.sqlite") as native:
        row=native.execute("SELECT project_id,model_provider,cwd,archived,created_at_ms,model FROM threads WHERE id=?",(tid,)).fetchone()
        if provider not in ("carbon_mac","openai") or not row or row[1]!=provider or row[3] or (provider=="carbon_mac" and row[5] not in (None,d.MODEL)):
            return None
        native_id=row[0]
        native_roots=tuple(Path(p[0]).resolve(strict=True) for p in native.execute("SELECT path FROM project_roots WHERE project_id=?",(native_id,))) if native_id else ()
    projects=desktop_projects(home)
    with readonly(home/".codex-global-state.sqlite") as db:
        state={k:json.loads(v) for k,v in db.execute("""SELECT key,value FROM settings WHERE scope='global' AND key IN
            ('thread-project-assignments','thread-project-membership-host-ids','app-server-project-id-by-legacy-project-id-by-host','projectless-thread-ids')""")}
    if tid in state.get("projectless-thread-ids",[]):return None
    host="local:"+str(home)
    if state.get("thread-project-membership-host-ids",{}).get(tid) not in (None,"local",host):return None
    saved=state.get("thread-project-assignments",{}).get(tid)
    if saved and (not isinstance(saved,dict) or saved.get("projectKind")!="local"):return None
    mapping=state.get("app-server-project-id-by-legacy-project-id-by-host",{}).get(host,{})
    matches=[k for k,v in mapping.items() if v==native_id] if native_id else []
    if native_id in projects and native_id not in matches:matches.append(native_id)
    if len(matches)>1:return None
    canonical=matches[0] if matches else None
    explicit=saved.get("projectId") if saved else None
    if canonical and explicit and canonical!=explicit:return None
    project=explicit or canonical
    if not project or project not in projects:return None
    roots=projects[project]["roots"]
    cwd=Path(row[2]).resolve(strict=True)
    # Never infer registration from a cwd match alone. An independently saved project ID is required.
    if cwd not in roots or native_id and (not native_roots or set(native_roots)!=set(roots)):return None
    return dict(project=project,root=str(cwd),native=native_id,created_ms=row[4])

def origin(root,tid):
    with readonly(root/"launcher.sqlite") as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='automatic_chats'").fetchone():
            return None
        return db.execute("SELECT project,root,native_project FROM automatic_chats WHERE id=?",(tid,)).fetchone()

def recheck(root,tid):
    existing=origin(root,tid)
    if existing:
        data=facts(root,tid)
        d.guard(data and (data["project"],data["root"],data["native"])==existing,STALE)

TOKEN=re.compile(r"(?:^|[\s`\x22'(])([A-Za-z0-9][A-Za-z0-9_@+./-]*[.][A-Za-z0-9]+)(?=$|[\s`\x22'),:;.!?])")
EDIT=re.compile(r"\b(?:fix|edit|add|update|implement|change|replace|refactor|correct|modify|repair|build)\b",re.I)
READ_ONLY=re.compile(r"\b(?:plan only|read.only|review only|do not (?:edit|change|modify)|don.t (?:edit|change|modify)|without (?:editing|changing|modifying))\b",re.I)
def named_profile(cwd,text):
    repo=Path(cwd)
    if not text or not scope.identity(repo,exact=True):return None
    names=[]
    for match in TOKEN.finditer(text):
        name=match[1]
        try:scope.valid_name(name)
        except ValueError:continue
        if name in names:continue
        if len(names)>=scope.MAX_FILES:raise ValueError("Name fewer reviewed source files")
        if not scope.git(repo,"--literal-pathspecs","ls-files","-z","--",name):continue
        names.append(name)
    if not names:return None
    edit=bool(EDIT.search(text) and not READ_ONLY.search(text))
    # Tests and host instructions/specs remain read-only under automatic source selection.
    writable=[n for n in names if edit and not re.search(r"(?:^|/)(?:tests?|specs?)(?:/|_)|(?:^|/)test_|(?:test|spec)[.]|[.]md$",n,re.I)]
    return {"repo":str(repo),"base":str(repo),"read":sorted(set(names)-set(writable)),"write":writable,"create":[],"test":None}

def extend_named(root,tid,text):
    folder=root/"chats"/tid
    mark=folder/"user-named-scope.json"
    if not mark.is_file() or not text:return
    with d.lock(folder/"turn.lock",wait=False):
        d.admit(root,tid)
        step=d.load(folder/"step.json") if (folder/"step.json").is_file() else {}
        if step.get("pending") or step.get("working"):return
        owner=d.load(mark)
        profile=named_profile(owner["root"],text)
        if not profile:return
        b=d.load(folder/"binding.json")
        new=list((set(profile["read"]+profile["write"])-set(b["original"])))
        promotable=set(profile["write"])&set(b["read"])
        if not new and not promotable:return
        repo=Path(owner["root"])
        rev=scope.git(repo,"rev-parse","HEAD").decode().strip()
        d.guard(not b["repo"] or (b["repo"]==str(repo) and b["revision"]==rev),"Git revision changed; review this chat's source profile")
        d.valid_source(b)
        d.guard(scope.contents(d.row_for(b))=={n:v for n,v in b["original"].items() if v is not None},"Review the previous pending patch before expanding this chat")
        added=scope.snapshot(repo,rev,new) if new else {}
        for n,data in added.items():
            d.guard(scope.working_hash(repo,n)==scope.digest(data),"A named working file has changes; use the local project scope editor")
        updated={**b,"repo":str(repo),"identity":scope.identity(repo,exact=True),"revision":rev,
            "original":{**b["original"],**{n:scope.digest(v) for n,v in added.items()}},
            "write":sorted(set(b["write"])|set(profile["write"]))}
        updated["read"]=sorted(set(updated["original"])-set(updated["write"]))
        d.guard(len(updated["original"])<=scope.MAX_FILES,"Release fewer individual files")
        stage=Path(b["workspace"])
        d.guard(sum(len(v) for v in added.values())+sum((stage/n).stat().st_size for n in b["original"])<=scope.MAX_BYTES,"Named source exceeds the bounded project release")
        d.valid_source(updated)
        created=[]
        try:
            for name,blob in added.items():
                dest=stage/name
                dest.parent.mkdir(parents=True,exist_ok=True)
                with dest.open("xb") as f:
                    created.append(dest);f.write(blob)
            d.dump(folder/"binding.json",updated)
        except BaseException:
            for item in created:item.unlink(missing_ok=True)
            raise
        d.dump(mark,{"released":sorted(updated["original"]),"root":str(repo)})
        with closing(sqlite3.connect(root/"launcher.sqlite",timeout=3)) as db, db:
            db.execute("UPDATE chats SET scope=? WHERE id=?",(json.dumps({"repo":str(repo),"base":str(repo),"read":updated["read"],"write":updated["write"],"create":[],"test":None}),tid))

def release(root,tid,text=None,preview=False):
    """Return a local notice instead of passing any native transcript to an unverified upstream."""
    cfg=configuration(root)
    import continuation_context
    chosen=continuation_context.registered(root,tid) and not continuation_context.verified(root,tid)["projectless"]
    if not cfg["enabled"] and not chosen:return DISABLED
    until=time.monotonic()+.75
    data=None
    while time.monotonic()<until:
        data=facts(root,tid)
        if data:break
        time.sleep(.05)
    if not data:return UNKNOWN
    if not isinstance(data["created_ms"],int) or (not chosen and data["created_ms"]<cfg["since_ms"]):return LEGACY
    if preview:return None
    directory=root/"chats"/tid
    with d.lock(root/"appwide.lock"):
        if configuration(root)!=cfg:return DISABLED
        if (directory/"revoked").exists():return STALE
        if (directory/"binding.json").exists():
            d.admit(root,tid)
            return None
        project,cwd,native=data["project"],data["root"],data["native"]
        with closing(sqlite3.connect(root/"launcher.sqlite",timeout=3)) as db:
            row=db.execute("SELECT project,root,live,native_project FROM chats WHERE id=?",(tid,)).fetchone()
            if row:return STALE
            entry=db.execute("SELECT scope FROM profiles WHERE project=?",(project,)).fetchone()
            preset=json.loads(entry[0]) if entry else None
            profile=preset

            try:
                args=verify(profile,[Path(cwd)])
            except (ValueError,OSError,KeyError,subprocess.SubprocessError):
                return PROFILE
            with db:
                db.execute("INSERT INTO chats(id,project,root,title,scope,live,native_project) VALUES(?,?,?,?,?,2,?)",
                           (tid,project,cwd,"Carbon project chat",json.dumps(profile),native))
                db.execute("INSERT INTO automatic_chats VALUES(?,?,?,?,?)",(tid,cfg["since_ms"],project,cwd,native))
            try:
                revision=args[args.index("--revision")+1] if args else None
                d.bind(root,tid,profile["repo"] if profile else None,revision,profile.get("read",[]) if profile else [],
                       profile.get("write",[]) if profile else [],profile.get("test") if profile else None,profile.get("create",[]) if profile else [])
                if not preset:
                    d.dump(directory/"user-named-scope.json",{"released":(profile["read"]+profile["write"]) if profile else [],"root":cwd})
            except (ValueError,OSError,RuntimeError,KeyError,subprocess.SubprocessError):
                with db:
                    db.execute("DELETE FROM automatic_chats WHERE id=?",(tid,))
                    db.execute("DELETE FROM chats WHERE id=?",(tid,))
                return PROFILE
    return None

def help_text(reason):
    return ("**Local Mac routing notice**\n\n"+reason+" No message or file was sent to Google for this request. "
            +"For project coding, start a new chat inside a saved Mac project. Type **Carbon help** for local options. "+STANDARD+".")

def allows_write(root,tid,names):
    return permits_files(root,tid,names,writing=True)

def permits_files(root,tid,names,*,writing):
    """Respect the persisted native sandbox for production integrations, including read-only chats."""
    checker=file_checker(root,tid,writing=writing)
    binding=d.load(root/"chats"/tid/"binding.json")
    return bool(binding.get("repo") and names and all(checker(Path(binding["repo"])/name) for name in names))

def file_checker(root,tid,*,writing):
    if not (root/"require-saved-project").exists():return lambda path:True
    owner=d.load(root/"host.json")
    with readonly(Path(owner["sqlite_home"])/"state_5.sqlite") as db:
        row=db.execute("SELECT sandbox_policy,archived,cwd FROM threads WHERE id=?",(tid,)).fetchone()
    if not row or row[1]:return lambda path:False
    policy=json.loads(row[0]) if isinstance(row[0],str) else {}
    kind=policy.get("type") if isinstance(policy,dict) else policy
    # The Mac stores its disabled permission profile as {"type":"disabled"} for a
    # sandbox-off native turn. This only removes the native sandbox veto. The selected
    # saved project, immutable source, ignored/protected paths and patch gates still apply.
    if policy=={"type":"disabled"} or kind in {"danger-full-access","dangerFullAccess"}:return lambda path:True
    cwd=Path(row[2]).resolve(strict=True)
    if kind in {"read-only","readOnly"}:return lambda path:not writing and path.is_relative_to(cwd)
    if kind in {"workspace-write","workspaceWrite"}:
        roots=[cwd,*[Path(r).resolve() for r in policy.get("writable_roots",[])]]
        return lambda path:any(path.is_relative_to(p) for p in roots)
    if kind!="managed":return lambda path:False
    fs=policy.get("file_system",{})
    if fs.get("type")=="unrestricted":return lambda path:True
    if fs.get("type")!="restricted":return lambda path:False
    def permitted(path):
        matching=[]
        for rule in fs.get("entries",[]):
            item=rule.get("path") or {}
            access=rule.get("access")
            if access not in {"read","write","deny"}:return False
            if item.get("type")=="glob_pattern":
                pattern=item.get("pattern")
                if not isinstance(pattern,str) or not pattern:return False
                # A restrictive glob takes precedence. Resolve both absolute and cwd-relative
                # names, including ancestor directories. Complex positive globs never grant extra scope.
                if access=="deny" or (writing and access=="read"):
                    if any(c in pattern for c in "{}[]"):return False
                    relative=str(path.relative_to(cwd)) if path.is_relative_to(cwd) else None
                    subjects=[path,*path.parents]
                    if relative:subjects.extend([Path(relative),*Path(relative).parents])
                    variants={pattern,pattern.replace("**/",""),pattern.removesuffix("/**")}
                    if any(fnmatch.fnmatchcase(str(p),v) for p in subjects for v in variants):return False
                continue
            if item.get("type")=="path":
                parent=Path(item.get("path") or "")
            elif item.get("type")=="special":
                spec=item.get("value") or {}
                kind=spec.get("kind")
                if kind=="root":parent=Path("/")
                elif kind=="project_roots":
                    relative=Path(spec.get("subpath") or ".")
                    if relative.is_absolute() or ".." in relative.parts:return False
                    parent=cwd/relative
                elif kind in {"minimal","slash_tmp","tmpdir"}:
                    # Ignore positive runtime/temp grants; never derive project authority from them.
                    if access=="deny" or (writing and access=="read"):
                        if kind=="minimal":return False
                        candidates=[Path("/tmp").resolve(),Path(os.environ.get("TMPDIR") or "/tmp").resolve()]
                        if any(path.is_relative_to(p) for p in candidates):return False
                    continue
                elif access=="deny" or (writing and access=="read"):return False
                else:continue
            elif access=="deny" or (writing and access=="read"):return False
            else:continue
            if not parent.is_absolute():
                if access=="deny" or (writing and access=="read"):return False
                continue
            if path.is_relative_to(parent):
                matching.append((len(parent.parts),access))
        if not matching:return False
        specificity=max(length for length,_ in matching)
        allowed={"write"} if writing else {"read","write"}
        return all(access in allowed for length,access in matching if length==specificity)
    return permitted
