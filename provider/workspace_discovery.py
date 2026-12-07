"""Lazy, local discovery for project-authorized native chats. Only selected source goes upstream."""
from contextlib import closing
import ast
import hashlib
import json
import stat
import time
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

import domain as d
import scope

SKIP = {"node_modules","vendor","target","deriveddata","build","dist","coverage","archives",
        "backups","private","customer","customers","clients","secrets","credentials","exports",
        "pods","carthage","checkouts","worktrees","__pycache__","fixtures-private"}
STOP = set("about add also and any app are available build can change check code could create existing feature file files fix from help implement into make need new only please project request should source support test tests that the their this update use with would".split())
SLICE = 24000
PAGE = 32
EDIT = re.compile(r"\b(add|allow|append|apply|build|change|create|correct|enable|extend|expand|fix|implement|increase|integrate|make|modify|patch|refactor|remove|repair|replace|support|update|write|rename|wire|introduce|adjust|rework|convert|port|migrate|rename|revise|improve|design|redesign|implement|integrate|optimize|optimise|configure|enable|disable|please do|go ahead|do that|proceed)\b",re.I)
READ_ONLY = re.compile(r"\b(read[ -]only|plan(?:ning)? only|review only|without (?:modifying|changing|editing|writing)|(?:do not|don't|never|no) (?:make changes|edit|modify|change|write))\b",re.I)

def requests_edit(text):
    text=text.replace("’","'")
    if READ_ONLY.search(text) or re.search(r"\b(?:no (?:file |code )?changes|(?:do not|don't) (?:make|apply) (?:any )?(?:file |code )?changes)\b",text,re.I):return False
    # Questions about implementation, reviews and design proposals stay read-only.
    # A courteous direct request ("could you fix...") is still an edit request.
    clauses=re.split(r"(?:[.!?]\s+|\s+(?:and then|then please)\s+)",text.strip(),flags=re.I)
    for clause in clauses:
        phrase=re.sub(r"^(?:(?:hey|hi|please)[, ]+)+","",clause.strip(),flags=re.I)
        phrase=re.sub(r"^(?:can|could|would|will) you (?:please )?","",phrase,flags=re.I)
        if re.match(r"^(?:find|check|look into)\b",phrase,re.I) and not re.search(r"\band (?:then )?(?:fix|implement|update|correct|repair)\b",phrase,re.I):continue
        if re.match(r"^(?:how|what|when|where|which|who|why|is|are|was|were|did|does|would|could|should|can|do you think|explain|describe|review|analy[sz]e|investigate|diagnose|inspect|assess|compare|evaluate|summari[sz]e|recommend|suggest|discuss|outline|plan|tell me|show me|walk me through)\b",phrase,re.I):
            continue
        if EDIT.search(phrase):return True
    return False

def words(text):
    return {w.removesuffix("s") for w in re.findall(r"[a-z0-9]{3,}",re.sub(r"([a-z])([A-Z])",r"\1 \2",text).lower()) if w not in STOP}

def clean_parts(path):
    return all(not part.startswith(".") and part.lower() not in SKIP and not scope.PROTECTED.search(part) for part in path.parts)

def safe_name(name):
    try:
        path=scope.valid_name(name)
        return clean_parts(path) and not ({"client-data","third_party","third-party","generated"} & set(p.lower() for p in path.parts))
    except (ValueError,TypeError):
        return False

def git_input(repo,args,data=None):
    cp=subprocess.run(["/usr/bin/git","--no-optional-locks","-C",str(repo),*args],input=data,
                      env=scope.git_env(),capture_output=True,timeout=30)
    if cp.returncode not in (0,1):
        raise ValueError("The saved Git checkout could not be inspected")
    return cp.stdout

def ignored(repo,names):
    if not names:return set()
    output=git_input(repo,["check-ignore","--no-index","-z","--stdin"],b"\0".join(x.encode() for x in names)+b"\0")
    return {v.decode() for v in output.split(b"\0") if v}

def locate(saved,text,excluded):
    if scope.identity(saved,exact=True):return saved
    # Never enumerate the working tree of another saved project or a nested checkout's descendants.
    repos=[]
    for folder,subdirs,_ in os.walk(saved,followlinks=False):
        base=Path(folder)
        if (base/".git").exists():
            subdirs[:]=[]
            if scope.identity(base,exact=True):repos.append(base)
            continue
        subdirs[:]=sorted(n for n in subdirs if clean_parts(Path(n)) and not (base/n).is_symlink() and base/n not in excluded)
    terms=words(text)
    ranked=sorted(((len(words(str(p.relative_to(saved))) & terms),str(p.relative_to(saved)),p) for p in repos),reverse=True)
    if ranked and ranked[0][0] and (len(ranked)==1 or ranked[0][0]>ranked[1][0]):
        return ranked[0][2]
    # A sole repo carrying this saved project's own distinctive name is a reasonable unambiguous target.
    if len(ranked)==1 and words(saved.name)&words(ranked[0][1]):return ranked[0][2]
    return None

def index_entries(binding,folder):
    repo=Path(binding["repo"])
    index=Path(scope.git(repo,"rev-parse","--path-format=absolute","--git-path","index").decode().strip())
    st=index.stat()
    key=[str(repo),binding["identity"],binding["revision"],st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns]
    cache=folder/"discovery-index.json"
    if cache.is_file():
        previous=d.load(cache)
        if previous.get("key")==key:return previous["entries"]
    result={}
    data=git_input(repo,["ls-files","--stage","-z"])
    for entry in data.split(b"\0"):
        head,sep,raw=entry.partition(b"\t")
        if not sep:continue
        meta=head.split()
        if len(meta)!=3 or meta[0] not in (b"100644",b"100755") or meta[2]!=b"0":continue
        try:name=raw.decode()
        except UnicodeError:continue
        if safe_name(name):result[name]=meta[1].decode()
    d.dump(cache,{"key":key,"entries":result})
    return result

def files(binding,folder):
    import auto_admit
    repo=Path(binding["repo"])
    readable=auto_admit.file_checker(folder.parent.parent,folder.name,writing=False)
    excluded=[Path(p) for p in binding.get("discovery_excluded",[])]
    names=[name for name in index_entries(binding,folder) if readable(repo/name) and not any((repo/name).is_relative_to(p) for p in excluded)]
    skip=ignored(repo,names)
    return [n for n in names if n not in skip]

def clean_search_bytes(repo,name,oid,accepted):
    parts=Path(name).parts
    fd=os.open(repo,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd);fd=child
        source=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
        with os.fdopen(source,"rb") as handle:
            info=os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size>scope.SOURCE_BYTE_LIMIT:return None
            data=handle.read(scope.SOURCE_BYTE_LIMIT+1)
    finally:os.close(fd)
    if len(data)>scope.SOURCE_BYTE_LIMIT:return None
    hasher=hashlib.sha256() if len(oid)==64 else hashlib.sha1()
    hasher.update(f"blob {len(data)}\0".encode())
    hasher.update(data)
    if hasher.hexdigest()!=oid and (not accepted or scope.digest(data)!=accepted):return None
    scope.check_text(data)
    return data.lower()

def search_worker():
    job=json.load(sys.stdin)
    repo=Path(job["repo"])
    terms=[v.encode() for v in job["terms"]]
    exact=job["exact"].encode() if job["exact"] else None
    for i,(name,oid,accepted,path_score) in enumerate(job["entries"]):
        score=0
        try:
            info=(repo/name).lstat()
            # Apple marks evicted iCloud/Files Provider content SF_DATALESS.
            if getattr(info,"st_flags",0) & 0x40000000:
                data=None
            else:data=clean_search_bytes(repo,name,oid,accepted)
            if data is not None:
                hits=sum(1 for term in terms if term in data)
                if hits:score=5*hits+path_score+(24 if exact and exact in data else 0)
        except (OSError,ValueError,UnicodeError):pass
        print(i,score,flush=True)

def content_matches(binding,folder,query,ordered,scored,page,terms):
    entries=index_entries(binding,folder)
    repo=Path(binding["repo"])
    chunk=ordered[page:page+2048]
    # A slow cloud-backed file can block at open/read even after a successful stat.
    # A separate local process bounds the whole search and returns only offsets/scores.
    packet={"repo":str(repo),"terms":sorted(terms,key=lambda w:(-len(w),w))[:12],
            "exact":query.strip().lower() if 2<=len(query.strip())<=100 else "",
            "entries":[(n,entries[n],binding["original"].get(n),scored[n]) for n in chunk]}
    proc=subprocess.Popen([sys.executable,"-E","-s","-B",str(Path(__file__).resolve()),"--search"],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            cwd=folder,env={"PATH":"/usr/bin:/bin","HOME":str(folder),"LANG":"en_US.UTF-8"})
    try:output,_=proc.communicate(json.dumps(packet).encode(),timeout=2.5)
    except subprocess.TimeoutExpired:
        proc.kill();output,_=proc.communicate()
    scores=[]
    inspected=0
    for line in output.splitlines():
        fields=line.split()
        if len(fields)!=2 or not all(f.isdigit() for f in fields):continue
        index,score=map(int,fields)
        if index!=inspected or index>=len(chunk):break
        if score:scores.append((score,chunk[index]))
        inspected+=1
    if inspected<len(chunk):inspected+=1  # skip the blocked file on continuation
    next_start=page+inspected if page+inspected<len(ordered) else None
    # Check positive matches against the immutable commit. A slow Git object cannot
    # prevent other, available candidates from appearing.
    scores.sort(key=lambda item:(-item[0],len(item[1]),item[1]))
    confirmed=[]
    deadline=time.monotonic()+1.5
    for score,name in scores:
        remaining=deadline-time.monotonic()
        if remaining<=0 or len(confirmed)==PAGE:break
        args=["/usr/bin/git","--no-optional-locks","-C",str(repo),"--literal-pathspecs","ls-tree","-z",binding["revision"],"--",name]
        try:cp=subprocess.run(args,capture_output=True,env=scope.git_env(),timeout=min(.35,remaining))
        except subprocess.TimeoutExpired:continue
        meta=cp.stdout.partition(b"\t")[0].split()
        if cp.returncode==0 and len(meta)==3 and meta[0] in (b"100644",b"100755") and meta[2].decode()==entries[name]:
            confirmed.append((score,name))
    return confirmed,next_start

def rank(binding,folder,query,page=0,*,content=True):
    names=files(binding,folder)
    terms=words(query)
    scored={n:sum(4 for t in terms if t in words(n)) for n in names}
    ordered=sorted(names,key=lambda n:(-scored[n],len(Path(n).parts),n))
    matches=[]
    next_start=None
    if content and terms:
        matches,next_start=content_matches(binding,folder,query,ordered,scored,page,terms)
    else:
        hits=[n for n in ordered if scored[n] or not terms]
        matches=[(scored[n],n) for n in hits[page:page+PAGE]]
        if page+PAGE<len(hits):next_start=page+PAGE
    return {"matches":[n for _,n in matches[:PAGE]],"cursor":page,"next_cursor":next_start,"more":next_start is not None}

def rooted(folder):
    root=folder.parent.parent
    tid=folder.name
    marker=next((folder/n for n in ("project-discovery.json","user-named-scope.json") if (folder/n).is_file()),None)
    if not marker:return None
    saved=Path(d.load(marker)["root"]).resolve(strict=True)
    with closing(sqlite3.connect((root/"launcher.sqlite").as_uri()+"?mode=ro",uri=True)) as db:
        row=db.execute("SELECT project,root FROM chats WHERE id=?",(tid,)).fetchone()
    d.guard(row and saved==Path(row[1]).resolve(strict=True),"Saved project assignment changed")
    from catalog import desktop_projects
    projects=desktop_projects(Path(d.load(root/"host.json")["codex_home"]))
    d.guard(row[0] in projects and saved in projects[row[0]]["roots"],"Saved project membership changed")
    excluded={p for identifier,record in projects.items() if identifier!=row[0] for p in record["roots"] if p.is_relative_to(saved)}
    d.guard(saved not in excluded,"Overlapping saved project memberships require a locally selected checkout")
    return saved,excluded

def recheck(folder,binding):
    if not binding.get("discover"):return
    authority=rooted(folder)
    d.guard(authority,"Automatic project scope was removed")
    saved,excluded=authority
    repo=Path(binding["repo"])
    d.guard(repo.is_relative_to(saved) and not any(repo.is_relative_to(p) or any((repo/n).is_relative_to(p) for n in binding["original"]) for p in excluded),
            "Previously selected code now belongs to a different saved project")
    import auto_admit
    reader=auto_admit.file_checker(folder.parent.parent,folder.name,writing=False)
    d.guard(all(reader(repo/n) for n in binding["original"]), "Native read access changed")
    binding["discovery_excluded"]=sorted(map(str,excluded))

def refresh(binding,folder):
    recheck(folder,binding)
    if binding.get("discover") and binding["repo"]:
        repo=Path(binding["repo"])
        rev=scope.git(repo,"rev-parse","HEAD").decode().strip()
        if rev!=binding["revision"]:
            d.guard(scope.identity(repo,exact=True)==binding["identity"] and
                    subprocess.run(["/usr/bin/git","-C",str(repo),"merge-base","--is-ancestor",binding["revision"],rev],
                                   env=scope.git_env(),capture_output=True).returncode==0,
                    "Repository history changed; use a new project chat")
            d.guard(scope.contents(d.row_for(binding))=={k:v for k,v in binding["original"].items() if v is not None},
                    "A local patch is pending; reconcile it before refreshing")
            candidate={**binding,"revision":rev}
            d.valid_source(candidate)
            for name,value in candidate["original"].items():
                obj=scope.git(repo,"--literal-pathspecs","ls-tree","-z",rev,"--",name)
                if value is None and not obj:continue
                meta=obj.partition(b"\t")[0].split()
                d.guard(len(meta)==3 and meta[0] in (b"100644",b"100755") and scope.digest(scope.git(repo,"cat-file","blob",meta[2].decode()))==value,
                        "Previously selected source changed at the new revision; use a new project chat")
            binding.update(candidate)
            d.dump(folder/"binding.json",binding)
    d.valid_source(binding)

def prepare(folder,binding,step,text):
    authority=rooted(folder)
    if not authority:return None
    saved,excluded=authority
    repo=Path(binding["repo"]) if binding["repo"] else locate(saved,text,excluded)
    if repo is None:
        return {"status":"No unambiguous checkout for this request. If source is needed, ask which component or saved project the user means."}
    d.guard(repo.is_relative_to(saved) and not any(repo.is_relative_to(p) or any((repo/n).is_relative_to(p) for n in binding["original"]) for p in excluded),"Selected checkout overlaps another saved project")
    binding.update(discover=True,discovery_excluded=sorted(map(str,excluded)))
    if not binding["repo"]:
        binding.update(repo=str(repo),identity=scope.identity(repo,exact=True),revision=scope.git(repo,"rev-parse","HEAD").decode().strip())
    d.dump(folder/"binding.json",binding)
    step["edit_requested"]=requests_edit(text)
    if binding.pop("discovered_test",False):
        binding["test"]=None
        d.dump(folder/"binding.json",binding)
    step["discovery"]=True
    return {"checkout":repo.name,"candidate_files":rank(binding,folder,text,content=False),"edits_requested":step["edit_requested"],
            "instructions":"You can discover project files yourself. search_sources(message=feature terms, paths=[] or [page number]) finds tracked source by name and content. If more is true, pass the exact next_cursor as the single string in paths to continue searching. read_files(paths) reads selected files. read_section(paths=[file],message=starting line number or literal text) shows more of a large file. For an edit request, replace_files may create a new eligible file or replace previously read source. For a partial read, use the before field with exact unique text from that file and content as its replacement. Existing committed tests are protected. Relevant existing Python unittest or Node tests are automatically selected before review. After a reviewed patch request apply_and_test even when the project needs a separate native build; report the actual receipt."}

def enroll(folder,binding,name,create=False,write=False):
    d.guard(safe_name(name),"Protected or unsupported source path")
    repo=Path(binding["repo"])
    target=repo/name
    saved,excluded=rooted(folder)
    import auto_admit
    d.guard(auto_admit.permits_files(folder.parent.parent,folder.name,[name],writing=False),"The native project policy restricts this file")
    d.guard(repo.is_relative_to(saved) and not any(target.is_relative_to(p) for p in excluded) and
            target.resolve()==target and not ignored(repo,[name]),"Path belongs to another project, is ignored, or is a symbolic link")
    for parent in target.parents:
        if parent==repo:break
        d.guard(not (parent/".git").exists(),"Nested checkout requires its own project scope")
    d.valid_source(binding)
    if name not in binding["original"]:
        entry=scope.git(repo,"--literal-pathspecs","ls-tree","-z",binding["revision"],"--",name)
        meta=entry.partition(b"\t")[0].split()
        if not entry:
            d.guard(create and not target.exists(),"Use an existing tracked file or a genuinely new source path")
            binding["create"].append(name)
            binding["original"][name]=None
        else:
            d.guard(len(meta)==3 and meta[0] in (b"100644",b"100755") and entry.partition(b"\t")[2]==name.encode()+b"\0","Regular tracked source required")
            d.guard(target.is_file() and target.stat().st_size<=scope.SOURCE_BYTE_LIMIT and int(scope.git(repo,"cat-file","-s",meta[2].decode()))<=scope.SOURCE_BYTE_LIMIT,"Source exceeds the single-file safety limit")
            data=scope.git(repo,"cat-file","blob",meta[2].decode())
            scope.check_text(data)
            digest=scope.digest(data)
            d.guard(scope.working_hash(repo,name)==digest and not scope.git(repo,"--literal-pathspecs","diff","--cached","--name-only",binding["revision"],"--",name),"Preserved a source file with pre-existing local changes")
            dest=Path(binding["workspace"])/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            with dest.open("xb") as f:f.write(data)
            binding["original"][name]=digest
            binding["read"].append(name)
    if write:
        # This only stages a proposal; review and integration independently require real native write permission.
        d.guard(name in binding["create"] or not is_test(name),"The independent project test must remain unchanged")
        if name not in binding["write"]:binding["write"].append(name)
        if name in binding["read"]:binding["read"].remove(name)
    d.dump(folder/"binding.json",binding)

def is_test(name):
    p=Path(name)
    return bool(re.search(r"(?:^test_.+\.py$|[.](?:test|spec)\.[jt]s$|_test\.[a-z]+$|tests?\.swift$)",p.name,re.I) or {"tests","test","spec"} & set(p.parts[:-1]))

def source(folder,binding,name,where="1"):
    enroll(folder,binding,name)
    data=(Path(binding["workspace"])/name).read_bytes().decode()
    lines=data.splitlines(keepends=True)
    if where.isdecimal():start=max(0,int(where)-1)
    else:
        position=data.find(where)
        if position<0:return {"match":False}
        start=max(0,data.count("\n",0,position)-3)
    selected=[]
    size=0
    for line in lines[start:]:
        if selected and size+len(line)>SLICE:break
        if len(line)>SLICE:raise ValueError("Source contains an oversized generated line")
        selected.append(line);size+=len(line)
    end=start+len(selected)
    return {"source":"".join(selected),"start_line":start+1,"end_line":end,"more":end<len(lines),"total_lines":len(lines)}

def choose_test(folder,binding,changed):
    if binding.get("test"):return
    options=[]
    target_words=set().union(*(words(n) for n in changed))
    extensions={Path(n).suffix.lower() for n in changed}
    for name in files(binding,folder):
        module=name[:-3].replace("/",".")
        if ".py" in extensions and re.fullmatch(r"(?:[A-Za-z_]\w*\.)*test_[A-Za-z0-9_]+",module) and name.endswith(".py"):
            cmd=["python3","-B","-m","unittest","-q",module]
        elif extensions & {".js",".jsx",".ts",".tsx",".mjs",".cjs"} and re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:test|spec)\.js",name):
            cmd=["node","--test",name]
        else:continue
        score=len(words(name)&target_words)
        options.append((score,name,cmd))
    ranked=sorted(options,key=lambda r:(-r[0],r[1]))
    if not ranked or (not ranked[0][0] and len(ranked)>1):return
    _,name,cmd=ranked[0]
    try:enroll(folder,binding,name)
    except ValueError:return
    binding["test"]=cmd
    binding["discovered_test"]=True
    d.dump(folder/"binding.json",binding)

def dependency_names(name,data):
    """Conventional relative JS and Python imports for the independent offline test mirror."""
    path=Path(name)
    package=path.parent.parts
    bases=set()
    def add_package(parts):
        for i in range(1,len(parts)+1):
            bases.add("/".join((*parts[:i],"__init__.py")))
    if name.endswith(".py"):
        add_package(package)
        try:tree=ast.parse(data,filename=name)
        except (SyntaxError,ValueError):return bases
        def module(parts):
            if not parts:return
            add_package(parts)
            bases.add("/".join(parts)+".py")
        for node in ast.walk(tree):
            if isinstance(node,ast.Import):
                for alias in node.names:module(alias.name.split("."))
            elif isinstance(node,ast.ImportFrom):
                if node.level>len(package)+1:continue
                prefix=list(package[:len(package)-node.level+1]) if node.level else []
                parts=prefix+(node.module.split(".") if node.module else [])
                module(parts)
                for alias in node.names:
                    if alias.name!="*":module(parts+[alias.name])
    elif name.endswith((".js",".mjs",".cjs")):
        for rel in re.findall(rb"(?:from\s*|require\(\s*|import\s*)['\x22](\.[^'\x22\r\n]+)['\x22]",data):
            base=os.path.normpath(str(path.parent/rel.decode()))
            if not base.startswith("../"):
                bases.update([base,base+".js",base+"/index.js"])
    return bases

def test_dependencies(folder,binding,mirror):
    """Keep locally imported dependencies in the verifier. Their contents are never included in model input."""
    if not binding.get("discover"):return {}
    import auto_admit
    repo=Path(binding["repo"])
    names=set(files(binding,folder))
    pending=list(binding["original"])
    seen=set(pending)
    additional={}
    while pending:
        current=pending.pop()
        source=mirror/current
        if not source.is_file():continue
        for name in dependency_names(current,source.read_bytes()) & (names-seen):
            seen.add(name)
            if not auto_admit.permits_files(folder.parent.parent,folder.name,[name],writing=False):continue
            path=repo/name
            if path.resolve()!=path or not path.is_file() or path.stat().st_size>scope.SOURCE_BYTE_LIMIT:continue
            data=path.read_bytes()
            if len(data)>scope.SOURCE_BYTE_LIMIT:continue
            try:scope.check_text(data)
            except (ValueError,UnicodeError):continue
            entry=scope.git(repo,"--literal-pathspecs","ls-tree","-z",binding["revision"],"--",name)
            meta=entry.partition(b"\t")[0].split()
            if len(meta)!=3 or meta[0] not in (b"100644",b"100755"):continue
            blob_hash=git_input(repo,["hash-object","--stdin"],data).decode().strip()
            if blob_hash!=meta[2].decode():continue
            dest=mirror/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(data)
            additional[name]=scope.digest(data)
            pending.append(name)
    return additional

if __name__=="__main__" and sys.argv[1:]==["--search"]:
    search_worker()
