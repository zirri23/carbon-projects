"""Read, stage and validate explicitly selected project source."""
import hashlib, json, os, re, shutil, stat, subprocess
from pathlib import Path

from site_config import mounted, settings
import tempfile




MAX_FILES = 24


MAX_BYTES = 256 * 1024
SOURCE_BYTE_LIMIT = 16 * 1024 * 1024


SOURCE_TYPES = {".c", ".cc", ".cpp", ".css", ".dart", ".go", ".h", ".hpp", ".html", ".java",
                ".js", ".jsx", ".kt", ".kts", ".m", ".md", ".mm", ".py", ".rb", ".rs", ".scss",
                ".sql", ".swift", ".ts", ".tsx", ".vue"}


MANIFEST_NAMES = {"package.json", "pubspec.yaml", "analysis_options.yaml", "pnpm-workspace.yaml",
                  "firebase.json", "firestore.rules", "storage.rules", "firestore.indexes.json",
                  "build.gradle", "settings.gradle", "gradle.properties", "gradle-wrapper.properties",
                  "libs.versions.toml", "project.pbxproj", "androidmanifest.xml", "info.plist",
                  "podfile", "gemfile", "cargo.toml", "pyproject.toml"}


PROTECTED = re.compile(r"(^|[_. /-])(credentials?|secrets?|tokens?|private[_. -]?keys?|keystores?|"
                       r"passwords?|signing|clients|client[_. -]?data|customer[_. -]?(data|exports?)|"
                       r"service[_. -]?accounts?|firebase[_. -]?adminsdk|google[_. -]?services?)"
                       r"([_. /-]|$)", re.I)


SENSITIVE_CONTENT = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|"
    rb"gh[pousr]_[A-Za-z0-9]{25,}|sk-(?:proj-)?[A-Za-z0-9_-]{28,}|"
    rb"(?i:[\x22']?type[\x22']?\s*:\s*[\x22']?service_account\b|"
    rb"(?:private[_-]?key(?:[_-]?id)?|client[_-]?secret|(?:access|refresh|auth)[_-]?token|"
    rb"api[_-]?key|aws[_-]?secret[_-]?access[_-]?key|password|(?:store|key)password|"
    rb"npm[_-]?token)[\x22']?\s*[:=]\s*[^\s,#}]+|"
    rb"https?://[^/\s:@]+:[^/\s@]+@)"
)


def git_env():
    return {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM":"1", "GIT_CONFIG_GLOBAL":"/dev/null",
           "GIT_OPTIONAL_LOCKS":"0", "GIT_TERMINAL_PROMPT":"0", "GIT_NO_REPLACE_OBJECTS":"1"}


def git(root, *args):
    return subprocess.run(["/usr/bin/git", "--no-optional-locks", "-C", str(root), *args],
                          env=git_env(), capture_output=True, check=True, timeout=6).stdout


def identity(path, exact=False):
    path = Path(path).resolve(strict=True)
    try:
        top, common = git(path, "rev-parse", "--path-format=absolute", "--show-toplevel",
                          "--git-common-dir").decode().splitlines()
    except (subprocess.SubprocessError, UnicodeError, ValueError):
        return None
    if exact and Path(top).resolve(strict=True) != path:
        return None
    return str(Path(common).resolve(strict=True))


def private_directory(label):
    site = settings()
    scratch = Path(site["scratch"])
    if not mounted(scratch, site["scratch_mount"]) or scratch.resolve(strict=True) != scratch:
        raise ValueError("Mount the configured scratch volume.")
    if scratch.stat().st_uid != os.getuid() or scratch.stat().st_mode & 0o022:
        raise ValueError("Expected an owner-controlled scratch directory.")
    if site.get("allocator"):
        result = subprocess.run([site["allocator"], "--directory", label], text=True, capture_output=True,
                                check=True, timeout=20)
        path = Path(result.stdout.strip())
    else:
        path = Path(tempfile.mkdtemp(prefix=label + ".", dir=scratch))
    if (path.resolve(strict=True) != path or not path.is_relative_to(scratch) or path == scratch
            or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077 or any(path.iterdir())):
        raise ValueError("Private scratch unavailable.")
    return path


def valid_name(text):
    path = Path(text)
    if (not text or str(path) != text or path.is_absolute() or any(c.startswith(".") for c in path.parts)
            or not re.fullmatch(r"[A-Za-z0-9_./+@ -]+", text)
            or (path.suffix.lower() not in SOURCE_TYPES and path.name.lower() not in MANIFEST_NAMES
                and not re.fullmatch(r"tsconfig(?:[.][a-z0-9_-]+)*[.]json", path.name.lower()))
            or PROTECTED.search(text)):
        raise ValueError("Select named, reviewed source files only")
    return path


def check_text(blob):
    blob.decode("utf-8")
    if b"\0" in blob:
        raise ValueError("Select UTF-8 source text only")
    if SENSITIVE_CONTENT.search(blob):
        raise ValueError("Selected text contains a credential-like value; sanitize an excerpt instead")


def snapshot(source, base, names):
    if not 1 <= len(names) <= MAX_FILES or len(set(names)) != len(names):
        raise ValueError("Select between 1 and 24 distinct source files")
    result = {}
    size = 0
    for name in names:
        valid_name(name)
        if base=="local-source":
            target=source/name
            if target.resolve(strict=True)!=target:raise ValueError("Select an ordinary local file")
            fd=os.open(target,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,"rb") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise ValueError("Select a regular local file")
                blob=f.read(MAX_BYTES-size+1)
            size+=len(blob)
            if size>MAX_BYTES:raise ValueError("Selected source exceeds 256 KiB")
            check_text(blob)
            result[name]=blob
            continue
        # Query tree entries at this immutable base. Symlinks and submodules are excluded.
        entry = git(source, "--literal-pathspecs", "ls-tree", "-z", base, "--", name)
        metadata, sep, filename = entry.rstrip(b"\0").partition(b"\t")
        if not sep or filename != name.encode() or not re.fullmatch(rb"100(644|755) blob [0-9a-f]{40,64}", metadata):
            raise ValueError("Select regular tracked source files at the reviewed revision")
        obj = metadata.split()[-1].decode()
        size += int(git(source, "cat-file", "-s", obj))
        if size > MAX_BYTES:
            raise ValueError("Selected source exceeds 256 KiB")
        blob = git(source, "cat-file", "blob", obj)
        check_text(blob)
        result[name] = blob
    return result


def digest(data):
    return hashlib.sha256(data).hexdigest()


def contents(row):
    workspace = Path(row["workspace"])
    if not workspace.is_dir():
        raise ValueError("Selected workspace unavailable")
    current = {}
    size = 0
    for path in workspace.rglob("*"):
        if path.is_symlink():
            raise ValueError("Review unexpected symbolic links in the staged output")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("Review unexpected staged output")
        name = str(path.relative_to(workspace))
        valid_name(name)
        size += path.stat().st_size
        if ((not row.get("discover") and (size > MAX_BYTES * 8 or len(current) >= MAX_FILES * 8))
                or path.stat().st_size > SOURCE_BYTE_LIMIT or (row.get("discover") and name not in row["discovery_names"])):
            raise ValueError("Staged output exceeds bounded review size")
        data = path.read_bytes()
        check_text(data)
        current[name] = digest(data)
    return current


def changes(row, current):
    original = json.loads(row["original"])
    delta = {name:(original.get(name), current.get(name)) for name in original.keys() | current.keys()
             if original.get(name) != current.get(name)}
    if row["writable"] and set(delta).difference(json.loads(row["writable"])):
        raise ValueError("The staged changes exceed the reviewed write scope. Reconcile before integration.")
    return delta


def working_hash(source, name):
    target = source / name
    if target.resolve() != target or target.is_symlink():
        raise ValueError("Review mapped source path before integration")
    if not target.exists():
        return None
    if not target.is_file() or target.stat().st_size > SOURCE_BYTE_LIMIT:
        raise ValueError("Review the unexpected source file before integration")
    return digest(target.read_bytes())


def make_patch(row, current, *, from_commit=False):
    source, workspace = Path(row["source"]), Path(row["workspace"])
    temp = private_directory("carbon-diff")
    try:
        before, after = temp / "a", temp / "b"
        before.mkdir()
        after.mkdir()
        for name, (base, new) in changes(row,current).items():
            if not from_commit:
                existing = working_hash(source, name)
                if existing == new:
                    continue
                if existing != base:
                    raise ValueError("The intended checkout changed. Review and reconcile the conflict in " + name)
            if base is not None:
                dest = before / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                if from_commit:
                    dest.write_bytes(git(source, "cat-file", "blob", row["revision"] + ":" + name))
                else:
                    dest.write_bytes((source / name).read_bytes())
                if digest(dest.read_bytes()) != base:
                    raise ValueError("Source changed during integration review")
            if new is not None:
                dest = after / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes((workspace / name).read_bytes())
                if digest(dest.read_bytes()) != new:
                    raise ValueError("Selection changed during integration review")
        proc = subprocess.run(["/usr/bin/git","diff","--no-index","--no-prefix","--binary",
                               "--no-ext-diff","--no-textconv","--no-renames","--","a","b"],
                              cwd=temp,env=git_env(),capture_output=True,timeout=10)
        if proc.returncode not in (0,1):
            raise ValueError("Unable to produce a reviewable local Git patch")
        return proc.stdout
    finally:
        shutil.rmtree(temp)
