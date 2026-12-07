"""Project metadata only. Restrict Carbon to projects actually saved in the Mac app."""
from contextlib import closing
from pathlib import Path
import json
import sqlite3


def project_roots(paths):
    if not isinstance(paths, list) or not paths:
        return ()
    roots = []
    for value in paths:
        if not isinstance(value, str):
            return ()
        path = Path(value)
        if not path.is_absolute() or ".chatgpt-projects" in path.parts or not path.is_dir():
            return ()
        root = path.resolve(strict=True)
        if root in (Path("/"), Path.home()) or ".chatgpt-projects" in root.parts:
            return ()
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def desktop_projects(home):
    path = home / ".codex-global-state.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        records = db.execute("""
            SELECT item.key, json_extract(item.value, '$.name'), json_extract(item.value, '$.rootPaths')
            FROM settings, json_each(settings.value) item
            WHERE scope = 'global' AND settings.key = 'local-projects'
        """).fetchall()
    projects = {}
    for identifier, label, raw_paths in records:
        if not isinstance(identifier, str) or identifier.startswith("g-p-") or not raw_paths:
            continue
        roots = project_roots(json.loads(raw_paths))
        if roots:
            projects[identifier] = {"name": str(label), "roots": roots}
    return projects


def native_id_for(native, roots):
    matches = []
    cursor = None
    while True:
        page = native.call("project/list", {"cursor": cursor, "limit": 100})
        for item in page["data"]:
            native_roots = project_roots([r["path"] for r in item["roots"]])
            if native_roots and set(native_roots) == set(roots):
                matches.append(item["id"])
        cursor = page["nextCursor"]
        if not cursor:
            break
    if len(matches) > 1:
        raise ValueError("More than one native project has these roots. Resolve the duplicate projects in Codex.")
    return matches[0] if matches else None
