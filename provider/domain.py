"""Private local binding, canonical review, and test/acceptance transactions."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import uuid

import checks
import scope

MODEL = "gemini-4-carbon-high"
TOOLS = {"review_changes": "Review the exact staged patch and changed files for this chat.",
         "apply_and_test": "Apply the exact reviewed patch. Run the selected independent test when available and report its actual status."}
REGISTRY = {"namespace":"carbon_workspace","tools":[{"name":name,"description":description,"inputSchema":{
    "type":"object","properties":{"permit":{"type":"string"}},"required":["permit"],"additionalProperties":False}}
    for name,description in TOOLS.items()]}

def guard(condition, message):
    if not condition:
        raise ValueError(message)

def state_root(path, create=False):
    root = Path(path).absolute()
    from site_config import mounted, settings, state_path
    site = settings()
    guard(root == state_path() and root.resolve() == root and mounted(root, site["storage_mount"]),
          "Expected the enrolled local state path and mounted storage")
    if create:
        root.mkdir(mode=0o700,exist_ok=True)
    guard(root.is_dir() and root.stat().st_uid==os.getuid() and not root.stat().st_mode & 0o077,"Private owner-only state required")
    return root

def uuid_name(value):
    guard(str(uuid.UUID(value))==value,"Invalid native chat ID")
    return value

def dump(path, data):
    tmp=path.with_name(path.name+'.'+secrets.token_hex(5))
    with tmp.open('x') as file:
        os.chmod(tmp,0o600)
        json.dump(data,file,ensure_ascii=False,sort_keys=True)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp,path)

def load(path):
    return json.loads(path.read_text())

@contextlib.contextmanager
def lock(path, *, wait=True):
    with path.open("a+") as file:
        try:
            fcntl.flock(file,fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise ValueError("Another operation is in progress for this chat")
        yield

def row_for(binding):
    return dict(source=binding["repo"], workspace=binding["workspace"], revision=binding["revision"],
                original=json.dumps(binding["original"]), writable=json.dumps(binding["write"]),
                discover=binding.get("discover",False),discovery_names=set(binding["original"]))

def bind(root,thread,repo,revision,read,write,test,create=()):
    tid=uuid_name(thread)
    if (root/"chats"/tid/"projectless-text.json").exists():
        guard(not any((repo,revision,read,write,test,create)),"Projectless text requires an empty workspace scope")
    admit(root,tid)
    directory=root/"chats"/tid
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    read,write,create=sorted(read),sorted(write),sorted(create)
    guard(len(set(read+write+create))==len(read+write+create),"Read and write lists must contain distinct individual files")
    desired=dict(repo=str(Path(repo).resolve(strict=True)) if repo else None,revision=revision,read=read,write=sorted(write+create),create=create,test=test)
    with lock(directory/"turn.lock",wait=False):
        cfg=directory/"binding.json"
        if cfg.exists():
            old=load(cfg)
            guard(not old["revoked"],"Native chat was revoked")
            guard(all(old[k]==v for k,v in desired.items()),"Selection changed; explicitly bind a fresh chat to the new scope")
            valid_source(old)
            return
        guard(bool(repo)==bool(revision) and bool(repo)==bool(read+write+create) and (not test or bool(write+create)),
              "Use an empty brief binding or a reviewed Git scope with named test or patch export")
        known,release={},{}
        identity=None
        if repo:
            repo=Path(repo).resolve(strict=True)
            identity=scope.identity(repo,exact=True)
            guard(identity and re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?',revision) and
                  scope.git(repo,"rev-parse","HEAD").decode().strip()==revision,"Exact Git checkout/revision required")
            guard(len(read+write+create)<=scope.MAX_FILES,"At most 24 individually released paths")
            release=scope.snapshot(repo,revision,read+write) if read+write else {}
            known={name:scope.digest(blob) for name,blob in release.items()}
            for name in create:
                scope.valid_name(name)
                guard(not scope.git(repo,"--literal-pathspecs","ls-tree","-z",revision,"--",name) and scope.working_hash(repo,name) is None,"New source must be absent at the released commit and in the checkout")
                known[name]=None
        stage=scope.private_directory("carbon-coordinator-source")
        binding=dict(**desired,identity=identity,thread=tid,revoked=False,original=known,workspace=str(stage),conversation=None)
        try:
            valid_source(binding)
            if test:
                guard(isinstance(test,list) and test and test[0] in {"python3","node"},"Use named Python/Node tests or omit the test to export the patch for your normal project workflow")
                checks.test_command(row_for(binding),test)
            for name,blob in release.items():
                p=stage/name
                p.parent.mkdir(parents=True,exist_ok=True)
                p.write_bytes(blob)
            dump(cfg,binding)
            dump(directory/"evidence.json",dict(provider="carbon_mac",model=MODEL,transport="authenticated loopback /v1/responses",
                  overages=False,created=time.time(),native_requests=[],google_calls=[],integrations=[],child_handoffs=[],worker_edits=[]))
        except BaseException:
            shutil.rmtree(stage,ignore_errors=True)
            raise

def valid_source(binding):
    guard(not binding["revoked"],"Native chat authorization was revoked")
    if not binding["repo"]:
        return
    repo=Path(binding["repo"])
    guard(scope.identity(repo,exact=True)==binding["identity"] and scope.git(repo,"rev-parse","HEAD").decode().strip()==binding["revision"],
          "Git identity or reviewed revision changed; establish a new reviewed binding")
    names=list(binding["original"])
    guard(not names or not scope.git(repo,"--literal-pathspecs","diff","--cached","--name-only","--no-ext-diff",binding["revision"],"--",*names),
          "A selected index entry changed")
    guard(all(scope.working_hash(repo,n)==h for n,h in binding["original"].items()),"Selected source changed outside this chat; reconcile before proceeding")

def event(directory,key,data):
    with lock(directory/"evidence.lock"):
        report=load(directory/"evidence.json")
        report[key].append(data)
        dump(directory/"evidence.json",report)

def brief(text):
    guard(isinstance(text,str) and 0<len(text.strip())<=30000,"Use one bounded text project request")
    scope.check_text(text.encode())
    guard(not re.search(r'<(?:/?(?:environment_context|system|developer|permissions instructions|app-context|skills_instructions|memory_summary|user_instructions))\b|^# AGENTS\.md instructions|BEGIN (?:RSA |OPENSSH )?PRIVATE KEY|(?:Authorization:\s*(?:Bearer|Basic)\s+\S+)|(?:\bBearer\s+[A-Za-z0-9_./+\-=]{20,})', text, re.I|re.M),
          "Native/private context cannot be forwarded; send only a standalone project request")
    return text.strip()

def integrate_reviewed(directory,binding,current,patch):
    """Called under the project lock after the canonical exact patch has been reviewed."""
    repo=Path(binding["repo"])
    admit(directory.parent.parent,binding["thread"])
    import auto_admit
    delta=scope.changes(row_for(binding),current)
    guard(auto_admit.allows_write(directory.parent.parent,binding["thread"],delta),"Native chat no longer permits these writes")
    import workspace_discovery as discovery
    discovery.recheck(directory,binding)
    guard(not (directory/"revoked").exists(),"Chat was revoked during review")
    valid_source(binding)
    guard(scope.contents(row_for(binding))==current and scope.make_patch(row_for(binding),current)==patch,"Patch or preimage changed during review")
    base=["/usr/bin/git","-C",str(repo),"apply","--whitespace=nowarn"]
    for extra in (["--check"],[]):
        cp=subprocess.run([*base,*extra,"-"],input=patch,env=scope.git_env(),capture_output=True,timeout=15)
        guard(cp.returncode==0,"Conflict while applying the selected patch")
    guard(all(scope.working_hash(repo,n)==v for n,v in current.items()),"Integrated source differs from the reviewed bytes")
    binding["original"]=current
    dump(directory/"binding.json",binding)

def apply_test(dir,binding,current,patch,sha):
    repo=Path(binding["repo"])
    project_lock=dir.parent.parent/("project-"+scope.digest(str(repo).encode())+".lock")
    with lock(project_lock):
        valid_source(binding)
        if not binding["test"]:
            guard(binding.get("discover"),"The fixed project profile requires a named independent test")
            changed=sorted(scope.changes(row_for(binding),current))
            integrate_reviewed(dir,binding,current,patch)
            result=dict(sha256=sha,changed_files=changed,after_sha256={n:current[n] for n in changed},
                        status="applied_unverified",applied=True,verified=False,test=None,
                        reason="Run the project's normal test/build workflow; no supported independent test was identified.",time=time.time())
            event(dir,"integrations",result)
            return result
        command=checks.test_command(row_for(binding),binding["test"])
        # Execute only the reviewed selected tree. The runtime permits reading its SDK; user files,
        # shell executables, writable host files and network access are excluded from this verifier.
        mirror=scope.private_directory("carbon-independent-test")
        try:
            for name,digest in current.items():
                data=(Path(binding["workspace"])/name).read_bytes()
                guard(scope.digest(data)==digest,"Staged source changed during test preparation")
                dest=mirror/name
                dest.parent.mkdir(exist_ok=True,parents=True)
                dest.write_bytes(data)
            import workspace_discovery as discovery
            dependencies=discovery.test_dependencies(dir,binding,mirror)
            # Fixed protected interpreter/SDK roots, explicitly excluding the user's general home.
            exe=Path(command[0]).resolve(strict=True)
            if binding['test'][0]=='python3':
                sdk=Path(sys.base_prefix).resolve(strict=True)
                framework=sdk/'Resources/Python.app/Contents/MacOS/Python'
                if framework.is_file():
                    exe=framework.resolve(strict=True)
            elif binding['test'][0]=='node':
                sdk=exe.parent.parent
            else:
                sdk=exe.parent.parent
            guard(sdk not in {Path('/'),Path.home(),Path('/Users'),Path('/Volumes')},"Unbounded SDK path")
            permitted=[mirror,sdk,Path('/System/Library'),Path('/System/Volumes/Preboot/Cryptexes/OS/System/Library'),Path('/usr/lib'),Path('/usr/share'),Path('/Library/Apple'),Path('/private/var/db/timezone')]
            if binding['test'][0]=='node':
                # Dynamic linker dependencies are versioned under Homebrew.
                # Homebrew's split Node runtime links libraries across its private Cellar.
                cellar = next((p for p in exe.parents if p.name == "Cellar"), None)
                if cellar is not None:
                    permitted.append(cellar)
            filters=" ".join("(subpath "+json.dumps(str(p))+")" for p in permitted)
            profile='(version 1)(deny default)(allow file-read-metadata)(allow sysctl-read)(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))(allow signal (target self))(allow process-exec (literal '+json.dumps(str(exe))+'))(allow file-read* '+filters+' (literal "/") (literal "/dev/null") (literal "/dev/urandom"))'
            env={"PATH":"/usr/bin:/bin","HOME":str(mirror),"TMPDIR":str(mirror),"LANG":"en_US.UTF-8","PYTHONDONTWRITEBYTECODE":"1","OPENSSL_CONF":"/dev/null"}
            proc=subprocess.Popen(["/usr/bin/sandbox-exec","-p",profile,str(exe),*command[1:]],cwd=mirror,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
            try:
                code=proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid,signal.SIGKILL)
                proc.wait()
                code=124
        finally:
            shutil.rmtree(mirror,ignore_errors=True)
        result=dict(sha256=sha,changed_files=sorted(n for n in current if current[n]!=binding["original"].get(n)),
                    after_sha256={n:current[n] for n in current if current[n]!=binding["original"].get(n)},
                    test=binding["test"],test_location="independent selected-source mirror on Mac",exit_code=code,verified=False,time=time.time())
        if code:
            result["status"]="test_failed"
            event(dir,"integrations",result)
            return result
        guard(all(scope.working_hash(repo,n)==sha for n,sha in dependencies.items()),"Local test dependencies changed during verification")
        integrate_reviewed(dir,binding,current,patch)
        result.update(local_test_dependencies=len(dependencies),verified=True,applied=True,status="verified",worker_workspace=binding["workspace"])
        event(dir,"integrations",result)
        return result

def native_action(root,action,args,thread):
    guard(not (root/"chats"/uuid_name(thread)/"projectless-text.json").exists(),"Projectless text chats have no native workspace tools")
    guard(action in TOOLS and isinstance(args,dict) and set(args)=={"permit"} and
          re.fullmatch(r"[0-9a-f]{64}",str(args["permit"])),"An exact attributed tool permit is required")
    tag=scope.digest(args["permit"].encode())
    ticket=root/"permits"/(tag+".json")
    guard(ticket.is_file(),"Unknown native permit")
    spec=load(ticket)
    guard(uuid_name(thread)==spec["thread"],"Tool call belongs to a different native chat")
    admit(root,thread)
    directory=root/"chats"/thread
    with lock(directory/"turn.lock"):
        req=load(ticket)
        binding=load(directory/"binding.json")
        guard(not binding["revoked"] and req["action"]==action,"The tool is outside the bound chat scope")
        if "response" in req:
            return req["response"]
        step=load(directory/"step.json")
        guard(step.get("pending")==tag and time.time()<req["expires"],"Expired or superseded native permit")
        import workspace_discovery as discovery
        discovery.recheck(directory,binding)
        valid_source(binding)
        row=row_for(binding)
        current=scope.contents(row)
        delta=scope.changes(row,current)
        guard(delta and set(delta)<=set(binding["write"]) and all(after for before,after in delta.values()),"Only changes to enrolled writable files can be integrated")
        patch=scope.make_patch(row,current)
        sha=scope.digest(patch)
        if action=="review_changes":
            import auto_admit
            manual_review=len(patch)>64_000 or (not binding["test"] and not binding.get("discover")) or not auto_admit.allows_write(root,thread,delta)
            facts=dict(sha256=sha,changed_files=sorted(delta),status="reviewed",bytes=len(patch))
            step["review"]=sha
            if manual_review:
                patches=directory/"patches"
                patches.mkdir(mode=0o700,exist_ok=True)
                path=patches/(sha+".patch")
                if path.exists():
                    guard(scope.digest(path.read_bytes())==sha,"Saved patch changed")
                else:
                    with path.open("xb") as f:
                        f.write(patch)
                facts.update(status="patch_exported",verified=False)
                event(directory,"integrations",dict(**facts,patch_path=str(path),time=time.time()))
                step["exported"]=True
            display={**facts,"patch":patch.decode() if len(patch)<=64_000 else None}
            if manual_review:
                display["patch_path"]=str(path)
        else:
            import auto_admit
            guard(auto_admit.allows_write(root,thread,delta),"Native chat is read-only. Use the exported patch and your approved host workflow")
            guard((binding["test"] or binding.get("discover")) and not step.get("exported") and req.get("sha")==sha==step.get("review"),"Reviewed bytes have changed")
            facts=apply_test(directory,binding,current,patch,sha)
            display=facts
        marker="CARBON_LOCAL_RESULT_"+secrets.token_hex(20)
        req.update(marker=marker,facts={k:v for k,v in facts.items() if k!="worker_workspace"},response=json.dumps(display)+"\n"+marker)
        dump(ticket,req)
        dump(directory/"step.json",step)
        return req["response"]

def admit(root,thread):
    if (root/"require-saved-project").exists():
        if (root/"chats"/uuid_name(thread)/"projectless-text.json").is_file():
            import projectless
            projectless.recheck(root,thread)
            return
        from membership import admits
        guard(admits(root,thread),"This chat no longer has a live saved-project launcher admission")
        import auto_admit
        auto_admit.recheck(root,thread)


def refresh(root,tid,revision):
    directory=root/"chats"/uuid_name(tid)
    admit(root,tid)
    with lock(directory/"turn.lock",wait=False):
        b=load(directory/"binding.json")
        guard(b["repo"] and not b["revoked"],"Active Git binding required")
        step=load(directory/"step.json") if (directory/"step.json").exists() else {}
        guard(not step.get("pending") and not step.get("working"),"Complete the current turn before refreshing")
        repo=Path(b["repo"])
        guard(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?",revision) and scope.git(repo,"rev-parse","HEAD").decode().strip()==revision,"Supply the actual full new HEAD")
        scope.git(repo,"merge-base","--is-ancestor",b["revision"],revision)
        existing=[n for n,v in b["original"].items() if v is not None]
        snapshot=scope.snapshot(repo,revision,existing) if existing else {}
        guard(all(scope.digest(data)==b["original"][n] for n,data in snapshot.items()),"Selected committed content changed from the last accepted bytes")
        for n,v in b["original"].items():
            if v is None:
                guard(not scope.git(repo,"--literal-pathspecs","ls-tree","-z",revision,"--",n),"Declared new path now exists")
        b["revision"]=revision
        valid_source(b)
        dump(directory/"binding.json",b)
