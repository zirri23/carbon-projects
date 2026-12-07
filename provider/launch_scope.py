"""A user-selected checkout and exact reusable path menu. Read no source file contents."""
from pathlib import Path
import json
import subprocess


def git(repo, *args):
    result = subprocess.run(["/usr/bin/git","--no-optional-locks","-C",str(repo),*args],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    if result.returncode:
        raise ValueError("Git could not verify the selected checkout.")
    return result.stdout.rstrip("\n")


def checkout(path):
    repo = Path(path).expanduser().resolve(strict=True)
    if repo != Path(git(repo,"rev-parse","--show-toplevel")).resolve(strict=True):
        raise ValueError("Select the checkout's top-level directory.")
    return repo


def verify(profile, roots):
    if not profile:
        return []
    repo, base = checkout(profile["repo"]), checkout(profile["base"])
    if not any(base==root or base.is_relative_to(root) for root in roots):
        raise ValueError("The selected source checkout is outside this saved project.")
    if repo != base:
        def common(p):
            return Path(git(p,"rev-parse","--path-format=absolute","--git-common-dir")).resolve(strict=True)
        listed = git(base,"worktree","list","--porcelain","-z").split("\0")
        if common(base) != common(repo) or "worktree "+str(repo) not in listed:
            raise ValueError("Git did not confirm the checked-out worktree belongs to this project.")
    new_files = profile.get("create",[])
    paths = profile["write"] + profile["read"] + new_files
    if not paths or len(set(paths)) != len(paths):
        raise ValueError("Select unique relative source paths.")
    for item in paths:
        rel = Path(item)
        if rel.is_absolute() or not rel.parts or any(p in (".","..",".git",".codex") for p in rel.parts) or str(rel) != item:
            raise ValueError("Each selected file must be an exact relative path.")
        resolved = repo / rel
        if item in new_files:
            if resolved.exists() or resolved.resolve(strict=False) != resolved or resolved.is_symlink():
                raise ValueError("New-file targets must be absent and inside the selected checkout.")
            continue
        if not resolved.is_file() or resolved.resolve(strict=True) != resolved:
            raise ValueError("The selected source must be a regular file without symlinks.")
        if not git(repo,"--literal-pathspecs","ls-files","--error-unmatch","--",item):
            raise ValueError("The source file must be tracked.")
    argv=["--repo",str(repo),"--revision",git(repo,"rev-parse","--verify","HEAD^{commit}")]
    for flag in ("write","read","create"):
        for path in profile.get(flag,[]):
            argv.extend(["--"+flag,path])
    test = profile.get("test")
    if test:
        if not isinstance(test,list) or not all(isinstance(x,str) and x for x in test):
            raise ValueError("Provide a JSON argv array for the independent check.")
        argv.extend(["--test-json",json.dumps(test)])
    return argv
