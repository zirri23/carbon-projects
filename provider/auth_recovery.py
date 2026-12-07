"""Read only categorical evidence from a dedicated, non-persisted official CLI diagnostic pipe."""
import json
import os
import pwd
import signal
import subprocess
import threading
import time

MARKERS=(
    b"Print mode: not authenticated, trying silent auth",
    b"keyringAuth: timed out after 10s, skipping keyring auth",
    b"Print mode: silent auth failed",
    b"Print mode: not logged in and no controlling terminal; cannot complete interactive login",
)

def owner_env(tmp):
    account=pwd.getpwuid(os.geteuid())
    if os.getuid()!=os.geteuid() or account.pw_uid==0 or not os.path.isabs(account.pw_dir):
        raise ValueError("An ordinary signed-in Mac user is required")
    env={k:os.environ[k] for k in ("LANG","TZ") if k in os.environ}
    env.update(HOME=account.pw_dir,USER=account.pw_name,LOGNAME=account.pw_name,
               PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",TMPDIR=str(tmp))
    return env

class DiagnosticPipe:
    """The writer FD is inherited only by this invocation. No log lines are returned or saved."""
    def __init__(self):
        self.reader,self.writer=os.pipe()
        self.finished=threading.Event()
        self.phase=0
        self.thread=threading.Thread(target=self._consume,daemon=True)
        self.thread.start()
    def _consume(self):
        try:
            with os.fdopen(self.reader,"rb") as stream:
                while True:
                    line=stream.readline(4096)
                    if not line:break
                    if self.phase<len(MARKERS) and line.rstrip().endswith(MARKERS[self.phase]):
                        self.phase+=1
        finally:
            self.finished.set()
    def close_writer(self):
        if self.writer is not None:
            os.close(self.writer)
            self.writer=None
    def matched(self):
        return self.finished.wait(timeout=1) and self.phase==len(MARKERS)

class PreInputAuthTimeout(ValueError):
    pass

def zero_usage(usage):
    return (isinstance(usage,dict) and all(type(usage.get(k)) is int and usage[k]==0 for k in ("total_tokens","input_tokens","output_tokens","thinking_tokens","cache_read_tokens"))
            and all(type(n) is int and n==0 for k,n in usage.items() if k.endswith("_tokens")))

def eligible(role,conversation,receipt,exitcode,trace):
    return bool(role=="read_only_child" and conversation is None and type(exitcode) is int and exitcode in (0,1)
                and receipt.get("provider_status")=="ERROR" and receipt.get("num_turns")==0
                and not receipt["init_seen"] and not receipt["input_may_have_been_written"] and zero_usage(receipt.get("usage"))
                and trace)

def usage_ready(agy,cwd,env,pulse):
    """A closed-stdin usage query with zero-turn actual return. Store only the verdict."""
    p=subprocess.Popen([str(agy),"usage","--json"],cwd=cwd,env=env,stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True)
    deadline=time.monotonic()+25
    try:
        while time.monotonic()<deadline:
            pulse()
            try:
                data,_=p.communicate(timeout=1)
                break
            except subprocess.TimeoutExpired:
                continue
        else:return False
        if p.returncode!=0 or not 0<len(data)<=1_000_000:return False
        try:r=json.loads(data)
        except (ValueError,TypeError):return False
        if not isinstance(r,dict):return False
        if r.get("event")=="result":r=r.get("result") or {}
        if not isinstance(r,dict):return False
        cmd=r.get("command") or {}
        if not isinstance(cmd,dict) or not isinstance(cmd.get("data"),dict):return False
        groups=cmd["data"].get("groups")
        return bool(r.get("status")=="SUCCESS" and type(r.get("num_turns")) is int and r["num_turns"]==0
                    and zero_usage(r.get("usage")) and cmd.get("name")=="usage" and isinstance(groups,list) and groups
                    and all(isinstance(x,dict) and isinstance(x.get("name"),str) and isinstance(x.get("buckets"),list) for x in groups))
    finally:
        if p.poll() is None:
            try:os.killpg(p.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            p.wait(timeout=5)
        if p.stdout:p.stdout.close()
