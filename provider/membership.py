"""Check native identity and current saved project for each Carbon provider and MCP request."""
from contextlib import closing
import fcntl
import json
from pathlib import Path
import sqlite3
import uuid
from catalog import desktop_projects

def held(state,thread):
    with (state/"launcher-locks"/thread).open("rb") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return True
        return False

def admits(state: Path, thread: str) -> bool:
    try:
        if str(uuid.UUID(thread))!=thread: return False
        owner=json.loads((state/"host.json").read_text());home=Path(owner["codex_home"])
        with closing(sqlite3.connect((state/"launcher.sqlite").as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            row=db.execute("SELECT project,root,live,native_project FROM chats WHERE id=?",(thread,)).fetchone()
        if not row or row[2] not in (1,2) or (row[2]==1 and not held(state,thread)): return False
        project=desktop_projects(home).get(row[0])
        if not project or Path(row[1]) not in project["roots"]: return False
        with closing(sqlite3.connect((home/".codex-global-state.sqlite").as_uri()+"?mode=ro",uri=True,timeout=1)) as ui:
            explicit_out=ui.execute("SELECT 1 FROM settings,json_each(settings.value) x WHERE scope='global' AND settings.key='projectless-thread-ids' AND x.value=? LIMIT 1",(thread,)).fetchone()
            if explicit_out: return False
            path='$.'+json.dumps(thread)
            assignment=ui.execute("SELECT json_extract(value, ?) FROM settings WHERE scope='global' AND key='thread-project-assignments'",(path,)).fetchone()
            if assignment and assignment[0]:
                current=json.loads(assignment[0])
                if current.get("projectKind")!="local" or current.get("projectId")!=row[0]: return False
        with closing(sqlite3.connect((Path(owner["sqlite_home"])/"state_5.sqlite").as_uri()+"?mode=ro",uri=True,timeout=1)) as native:
            meta=native.execute("SELECT model_provider,cwd,archived,project_id FROM threads WHERE id=?",(thread,)).fetchone()
        return bool(meta and meta[0]=="carbon_mac" and not meta[2] and Path(meta[1]).resolve(strict=True)==Path(row[1])
                    and (not row[3] or meta[3]==row[3]))
    except (OSError,KeyError,ValueError,TypeError,RuntimeError,sqlite3.Error):
        return False
