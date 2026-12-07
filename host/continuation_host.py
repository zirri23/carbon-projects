"""Create and recover explicit Carbon forks without starting a turn or changing the source."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
import uuid

from catalog import desktop_projects, native_id_for
import auto_admit
import domain as d
import inchat_control
import projectless


def unavailable(reason):
    return {'status': 'unavailable', 'reason': reason}


def native_identity(client):
    page = client.call('accountSession/list', {'refreshWorkspaceMetadata': False})
    active = [v for v in page['sessions'] if v.get('isActive') and v['sessionId'] == page.get('activeSessionId')]
    d.guard(len(active) == 1, 'A signed-in local account is required.')
    who, account = active[0].get('userId'), active[0].get('selectedWorkspaceAccountId')
    d.guard(who and account, 'The signed-in account could not be verified.')
    return who, account, hashlib.sha256(json.dumps([who, account]).encode()).hexdigest()


def row(db, tid, user):
    result = db.execute('''SELECT id,model_provider,cwd,project_id,archived,thread_source,creator_user_id,
        creator_account_id,source,model,created_at_ms,rollout_path,substr(title,1,170) as display_title FROM threads WHERE id=?''', (tid,)).fetchone()
    if (not result or result['archived'] or result['source'] not in ('vscode', 'cli', 'exec')
            or result['creator_user_id'] != user[0] or result['creator_account_id'] not in user[:2]):
        return None
    return result


def scope_for(state, info):
    if not info:
        return None
    tid, provider = info['id'], info['model_provider']
    facts = auto_admit.facts(state, tid, provider)
    if facts:
        return ('project', facts['project'], facts['native'], facts['root'])
    if projectless.identity(state, tid, provider):
        return ('projectless', None, None, None)
    return None


def current_rollout(state, source):
    home = Path(d.load(state / 'host.json')['codex_home'])
    path = Path(source['rollout_path'])
    d.guard(path.is_file() and path.resolve() == path and path.is_relative_to((home / 'sessions').resolve())
            and source['id'] in path.name, 'The source rollout could not be verified.')
    return path


def fork_header(state, target, source, tag):
    # The native read response can omit threadSource. The native DB and the persisted
    # target session header both carry it on supported Mac builds.
    path = current_rollout(state, target)
    with path.open('rb') as f:
        line = f.readline(2_000_001)
    if not line.endswith(b'\n') or len(line) > 2_000_000:
        return False
    frame = json.loads(line)
    metadata = frame.get('payload') or {}
    return (frame.get('type') == 'session_meta' and metadata.get('id') == target['id']
            and metadata.get('model_provider') == 'carbon_mac' and metadata.get('forked_from_id') == source
            and metadata.get('thread_source') == tag)


def no_conflicting_ui_assignment(state, tid):
    home = Path(d.load(state / 'host.json')['codex_home'])
    with auto_admit.readonly(home / '.codex-global-state.sqlite') as db:
        values = {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM settings WHERE scope='global' AND key IN ('thread-project-assignments','thread-project-membership-host-ids')")}
    return (tid not in values.get('thread-project-assignments', {}) and
            values.get('thread-project-membership-host-ids', {}).get(tid) in (None, 'local', 'local:' + str(home)))


def validate_record(state, db, client, user, rec):
    source = row(db, rec['source'], user)
    target = row(db, rec['thread'], user)
    if not source or not target or rec['account'] != user[2] or source['model_provider'] != 'openai':
        return None
    original = scope_for(state, source)
    expected = ('projectless', None, None, None) if rec['projectless'] else ('project', rec['desktop_project_id'], rec['source_project_id'], rec['source_cwd'])
    if (original != expected or target['model_provider'] != 'carbon_mac' or target['model'] not in (None, d.MODEL)
            or target['thread_source'] != rec['tag'] or target['project_id'] != rec['target_project_id']
            or source['cwd'] != rec['source_cwd'] or source['cwd'] != target['cwd']
            or target['id'] == source['id'] or len(rec['tag']) != len('carbon_continuation_') + 32):
        return None
    if rec['projectless']:
        if not no_conflicting_ui_assignment(state, target['id']):
            return None
    elif scope_for(state, target) != ('project', rec['desktop_project_id'], rec['target_project_id'], rec['source_cwd']):
        return None
    current = client.call('thread/read', {'threadId': target['id'], 'includeTurns': False})['thread']
    if (current.get('forkedFromId') != source['id'] or current.get('threadSource') not in (None, rec['tag'])
            or not fork_header(state, target, source['id'], rec['tag'])
            or current.get('id') != target['id'] or current.get('modelProvider') != 'carbon_mac'):
        return None
    return {**rec, 'status': 'ready', 'target': target['id']}


def resources(state):
    home = d.load(state / 'host.json')
    _, client = inchat_control.native_host(state, home)
    return client, Path(home['sqlite_home']) / 'state_5.sqlite'


def validate(state, target):
    """A saved map cannot grant access once either native chat moved or the account changed."""
    target = d.uuid_name(target)
    path = state / 'continuations' / (target + '.json')
    if not path.is_file() or path.is_symlink():
        return None
    rec = d.load(path)
    if rec.get('thread') != target:
        return None
    client, database = resources(state)
    with closing(client), auto_admit.readonly(database) as db:
        db.row_factory = sqlite3.Row
        return validate_record(state, db, client, native_identity(client), rec)


def candidates(state, db, client, user, scope, selector):
    try:
        exact_id = str(uuid.UUID(selector))
    except ValueError:
        exact_id = None
    opts = {'modelProviders': ['openai'], 'currentAccountOnly': True, 'limit': 80,
            'sortKey': 'updated_at', 'sortDirection': 'desc', 'sourceKinds': ['cli', 'vscode', 'exec']}
    if exact_id:
        opts['includedThreadIds'] = [exact_id]
    elif selector:
        opts['searchTerm'] = selector
    matches = []
    while True:
        page = client.call('thread/list', opts)
        for thread in page['data']:
            source = row(db, thread['id'], user)
            if not source or source['model_provider'] != 'openai':
                continue
            title = thread.get('name') or source['display_title'] or 'Untitled Codex chat'
            if exact_id and thread['id'] != exact_id or not exact_id and selector.casefold() not in title.casefold():
                continue
            eligible = scope_for(state, source)
            if eligible and eligible[:2] == scope[:2]:
                matches.append({'id': source['id'], 'title': title})
                if len(matches) >= 12:
                    return matches
        if not page.get('nextCursor') or exact_id:
            return matches
        opts['cursor'] = page['nextCursor']


def cutoff_at_source(path, cut):
    # A second app-server may label another process's live turn interrupted. Native
    # lastTurnId can still safely fork through an earlier positively identified completion.
    cap = 12 * 1024 * 1024
    with path.open('rb') as f:
        size = os.fstat(f.fileno()).st_size
        start = max(0, size - cap)
        f.seek(start)
        if start:
            f.readline(cap)
        data = f.read(size - f.tell())
    later = not data.endswith(b'\n')
    lines = data.splitlines()
    if later:
        lines = lines[:-1]
    for line in reversed(lines):
        if not any(word in line for word in (b'task_started', b'task_complete', b'turn_aborted', b'turn_completed')):
            continue
        try:
            frame = json.loads(line)
        except (UnicodeError, ValueError):
            return None
        event = frame.get('payload') or {}
        if frame.get('type') != 'event_msg':
            continue
        kind, turn = event.get('type'), event.get('turn_id')
        if kind in ('task_complete', 'turn_completed') and turn:
            return (cut, later) if turn == cut else None
        if kind in ('task_started', 'turn_aborted'):
            later = True
    return None


def checkpoint(state, client, native_source):
    tid = native_source['id']
    source = client.call('thread/read', {'threadId': tid, 'includeTurns': False})['thread']
    later = (source.get('status') or {}).get('type') == 'active'
    opts = {'threadId': tid, 'sortDirection': 'desc', 'itemsView': 'notLoaded', 'limit': 35}
    while True:
        page = client.call('thread/turns/list', opts)
        for turn in page['data']:
            if turn['status'] == 'completed':
                cut = d.uuid_name(turn['id'])
                verified = cutoff_at_source(current_rollout(state, native_source), cut)
                return (cut, later or verified[1]) if verified else None
            later = True
        if not page.get('nextCursor'):
            return None
        opts['cursor'] = page['nextCursor']


def fork_matched(state, db, client, user, scope, match):
    source = row(db, match['id'], user)
    source_scope = scope_for(state, source)
    if not source_scope or source_scope[:2] != scope[:2]:
        return unavailable('The source has moved.')
    scope = source_scope
    key = hashlib.sha256(json.dumps([source['id'], user[2], scope]).encode()).hexdigest()
    folder = state / 'continuations'
    intents = folder / 'intents'
    intents.mkdir(mode=0o700, parents=True, exist_ok=True)
    rec_path = intents / (key + '.json')
    with d.lock(intents / (key + '.lock')):
        existing = rec_path.is_file()
        if existing:
            record = d.load(rec_path)
            if record.get('thread'):
                return validate_record(state, db, client, user, record) or unavailable('The continuing copy was archived, moved, or changed account.')
        else:
            anchor = checkpoint(state, client, source)
            if not anchor:
                return unavailable('This source has no independently verified completed turn yet. Try its earlier original or a chat with a completed turn of its own.')
            cut, later = anchor
            target_project = source['project_id']
            if scope[0] == 'project' and not target_project:
                home = Path(d.load(state / 'host.json')['codex_home'])
                target_project = native_id_for(client, desktop_projects(home)[scope[1]]['roots'])
                if not target_project:
                    return unavailable('The source project has no matching saved native project.')
            record = {'version': 1, 'target_project_id': target_project, 'source_bytes': current_rollout(state, source).stat().st_size, 'source': source['id'], 'completed_turn': cut, 'later_turn_excluded': later, 'source_provider': 'openai',
                      'projectless': scope[0] == 'projectless', 'source_project_id': source['project_id'],
                      'desktop_project_id': scope[1], 'source_cwd': source['cwd'], 'account': user[2],
                      'tag': 'carbon_continuation_' + secrets.token_hex(16), 'created_ms': time.time_ns() // 1_000_000,
                      'writer_pid': client.proc.pid}
            d.dump(rec_path, record)
        found = db.execute('SELECT id FROM threads WHERE thread_source=?', (record['tag'],)).fetchall()
        if len(found) > 1:
            return unavailable('The native fork tag has more than one match. Open a known copy from your chat history.')
        if found:
            target = found[0][0]
        else:
            if existing:
                try:
                    os.kill(record['writer_pid'], 0)
                except ProcessLookupError:
                    pass
                else:
                    return unavailable('An earlier fork request is still settling. Try this command again shortly.')
                record['writer_pid'] = client.proc.pid
                d.dump(rec_path, record)
            checked = checkpoint(state, client, source)
            if scope_for(state, row(db, source['id'], user)) != scope or not checked:
                return unavailable('The last completed turn could not be verified yet. Let the source finish, then try again.')
            record['later_turn_excluded'] |= checked[1] or checked[0] != record['completed_turn']
            d.dump(rec_path, record)
            opts = {'threadId': source['id'], 'lastTurnId': record['completed_turn'], 'modelProvider': 'carbon_mac',
                    'model': d.MODEL, 'threadSource': record['tag'], 'attachToSource': False,
                    'deferGoalContinuation': True, 'excludeTurns': True, 'ephemeral': False}
            target = client.call('thread/fork', opts)['thread']['id']
        record['thread'] = d.uuid_name(target)
        if not record['source_project_id'] and record['target_project_id']:
            # Legacy Desktop assignment exists only on the source. Assign only the freshly tagged copy.
            own = row(db, target, user)
            current = client.call('thread/read', {'threadId': target, 'includeTurns': False})['thread']
            if (own and not own['project_id'] and current.get('forkedFromId') == source['id']
                    and own['thread_source'] == record['tag'] and own['model_provider'] == 'carbon_mac'
                    and fork_header(state, own, source['id'], record['tag'])
                    and own['cwd'] == source['cwd'] and no_conflicting_ui_assignment(state, target)):
                client.call('thread/metadata/update', {'threadId': target, 'projectId': record['target_project_id']})
        verified = validate_record(state, db, client, user, record)
        if not verified:
            return unavailable('The native origin or scope of the continuing copy could not be verified.')
        target_info = client.call('thread/read', {'threadId': target, 'includeTurns': False})['thread']
        if not target_info.get('name'):
            name = ' '.join(str(match['title']).split())[:140]
            client.call('thread/name/set', {'threadId': target, 'name': 'Carbon · ' + name})
        target_record = {k: v for k, v in record.items() if k != 'writer_pid'}
        d.dump(folder / (target + '.json'), target_record)
        d.dump(rec_path, target_record)
        return {**target_record, 'status': 'ready', 'target': target}


def prepare(state, invoking_tid, selector):
    if not isinstance(selector, str) or len(selector) > 150 or any(ord(c) < 32 for c in selector):
        return unavailable('Enter a short title or one chat ID.')
    selector = selector.strip()
    client, database = resources(state)
    with closing(client), auto_admit.readonly(database) as db:
        db.row_factory = sqlite3.Row
        user = native_identity(client)
        caller = row(db, d.uuid_name(invoking_tid), user)
        if not caller or caller['model_provider'] != 'carbon_mac':
            return unavailable('Use a signed-in Carbon chat on this Mac.')
        scope = scope_for(state, caller)
        if not scope:
            return unavailable('Open a saved local project or a signed-in projectless Carbon chat.')
        choices = candidates(state, db, client, user, scope, selector)
        if not choices:
            return unavailable('No matching eligible Standard chat was found in this project or projectless scope.')
        if not selector or len(choices) != 1:
            return {'status': 'choose', 'choices': choices}
        return fork_matched(state, db, client, user, scope, choices[0])
