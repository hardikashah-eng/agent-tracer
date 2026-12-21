"""Cursor agent runs as traces: `cursor-agent --output-format stream-json` logs, and (opt-in) the IDE's chat store.

1. Cursor CLI stream-json (preferred; a format Cursor publishes for scripting at
   cursor.com/docs/cli/reference/output-format). One JSON object per line:
   `system`/`init` (session_id, model, cwd), `user` and `assistant` (`message.content[]`
   text blocks), `tool_call` `started`/`completed` sharing a `call_id` (the `tool_call`
   object holds one key such as `readToolCall`, `editToolCall`, `shellToolCall` or
   `function`, with `args` and, when completed, `result.success|error|rejected`), and a
   final `result` (`duration_ms`, `is_error`). The lines carry no timestamps, so events are
   spread across the run's `duration_ms` in file order and the session says so.

2. Cursor IDE chat history, `state.vscdb` in Cursor's `User/globalStorage` folder.
   UNDOCUMENTED: this is Cursor's private SQLite store, not an export format. It is opened
   read-only, only when its path is passed (or `--cursor-ide`), and every composer is
   checked against the shape this parser knows (`cursorDiskKV` table, `composerData:<id>`
   with a known `_v`, `bubbleId:<composer>:<bubble>` rows); anything else is skipped and
   counted, never guessed at. Thinking text is never imported.
"""
import json
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from .common import Timeline, bounded, parse_ts, preview, read_jsonl, stable_session_id, text_length, tool_error

SOURCE = 'cursor-cli'
IDE_SOURCE = 'cursor-ide'
STREAM_TYPES = {'system', 'user', 'assistant', 'tool_call', 'result'}
KNOWN_COMPOSER_VERSIONS = {1, 2, 3}
ANY_SCHEMA_ENV = 'AGENT_TRACER_CURSOR_ANY_SCHEMA'
MAX_BUBBLES = 50_000
EDIT_KINDS = {'write': 'write', 'edit': 'edit', 'delete': 'delete', 'searchReplace': 'edit', 'strReplace': 'edit'}


def _num(value):
    return value if type(value) is int and value >= 0 else 0


def _ms(value):
    """Epoch milliseconds (int/float or numeric string) or ISO time to epoch seconds."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        return value / 1000.0 if value > 1e11 else float(value)
    if isinstance(value, str) and value:
        if value.isdigit():
            return _ms(int(value))
        return parse_ts(value)
    return None


def _blocks_text(message):
    content = message.get('content') if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    return '\n'.join(b.get('text', '') for b in content or [] if isinstance(b, dict) and b.get('type') == 'text'
                     and isinstance(b.get('text'), str))


def tool_parts(tool_call):
    """(name, args, result) from a stream-json `tool_call` object (`readToolCall`, `function`, ...)."""
    if not isinstance(tool_call, dict) or not tool_call:
        return 'tool', {}, None
    key = next(iter(tool_call))
    body = tool_call[key] if isinstance(tool_call[key], dict) else {}
    if key == 'function':
        raw = body.get('arguments')
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            args = raw
        return body.get('name') or 'function', args if args is not None else {}, body.get('result')
    name = key[:-len('ToolCall')] if key.endswith('ToolCall') else key
    return name or 'tool', body.get('args') if body.get('args') is not None else {}, body.get('result')


def tool_outcome(result):
    """(text, failed) from `result.success|error|rejected`; shell runs fail on a non-zero exit code."""
    if not isinstance(result, dict):
        return ('' if result is None else str(result)), False
    if 'error' in result or 'rejected' in result or 'failure' in result:
        body = result.get('error', result.get('rejected', result.get('failure')))
        text = (body.get('message') or body.get('error')) if isinstance(body, dict) else body
        return (text if isinstance(text, str) else json.dumps(body, ensure_ascii=False, default=str)), True
    body = result.get('success', result)
    if isinstance(body, dict):
        code = body.get('exitCode', body.get('exit_code'))
        for key in ('content', 'output', 'stdout', 'text', 'interleavedOutput'):
            if isinstance(body.get(key), str):
                text = body[key]
                if isinstance(body.get('stderr'), str) and body['stderr'] and key != 'stderr':
                    text = f'{text}\n{body["stderr"]}' if text else body['stderr']
                return text, type(code) is int and code != 0
        return json.dumps(body, ensure_ascii=False, default=str), type(code) is int and code != 0
    return ('' if body is None else str(body)), False


def file_edit(name, args, result):
    kind = EDIT_KINDS.get(name)
    if kind is None or not isinstance(args, dict):
        return None
    path = args.get('path') or args.get('file_path') or args.get('target_file') or args.get('relativeWorkspacePath')
    if not isinstance(path, str):
        return None
    edit = {'path': path, 'op': kind}
    body = result.get('success') if isinstance(result, dict) else None
    if isinstance(body, dict):
        for src, dst in (('linesAdded', 'added_lines'), ('linesRemoved', 'removed_lines'), ('linesCreated', 'added_lines')):
            if type(body.get(src)) is int:
                edit[dst] = body[src]
    return edit


def normalize_usage(usage):
    """Token counts in either snake_case or camelCase; cache reads are a subset of input."""
    if not isinstance(usage, dict):
        return None
    get = lambda *keys: next((_num(usage[k]) for k in keys if k in usage), 0)  # noqa: E731
    inp, out = get('input_tokens', 'inputTokens'), get('output_tokens', 'outputTokens')
    read, write = get('cache_read_tokens', 'cacheReadTokens', 'cached_tokens'), get('cache_write_tokens', 'cacheWriteTokens')
    if not (inp or out or read or write):
        return None
    total = inp + read + write
    return {'input_tokens': total, 'output_tokens': out, 'total_tokens': total + out, 'cached_tokens': read,
            'cache_read_input_tokens': read, 'cache_creation_input_tokens': write, 'uncached_input_tokens': inp}


# ---------------------------------------------------------------- CLI stream-json

def looks_like(obj):
    kind = obj.get('type')
    if kind not in STREAM_TYPES or not isinstance(obj.get('session_id'), str):
        return False
    if kind == 'tool_call':
        return isinstance(obj.get('call_id'), str) and isinstance(obj.get('tool_call'), dict)
    if kind in ('user', 'assistant'):
        return isinstance(obj.get('message'), dict) and 'sessionId' not in obj
    return 'payload' not in obj


def _event_ts(obj):
    for key in ('timestamp_ms', 'timestamp'):
        ts = _ms(obj.get(key))
        if ts is not None:
            return ts
    return None


def parse(path):
    timeline = Timeline()
    meta = {'source': SOURCE, 'path': str(path)}
    native_id, goal, model = None, None, 'cursor'
    current, calls, open_tools, skipped = None, 0, {}, 0
    result_obj, any_ts = None, False

    def close():
        nonlocal current
        if current is None:
            return
        after = current['after']
        after['ts'] = current['end']
        if current['text']:
            after['payload']['text'] = preview('\n'.join(current['text']))
        if current['tools']:
            after['payload']['tool_calls'] = current['tools']
        current = None

    def open_call(ts):
        nonlocal current, calls
        if current is None:
            calls += 1
            cid, base = f'cursor-response-{calls}', {'model': model, 'source': SOURCE}
            timeline.add(ts, 'llm.before', model, dict(base), call_id=cid)
            # Reserved now so the response sorts before the tool calls it makes; completed in close().
            current = {'id': cid, 'end': ts, 'text': [], 'tools': [],
                       'after': timeline.add(ts, 'llm.after', model, dict(base), call_id=cid)}
        current['end'] = ts if ts is not None else current['end']
        return current

    for _, obj in read_jsonl(path):
        if '_skipped' in obj:
            skipped += obj['_skipped']
            continue
        if not looks_like(obj):
            continue
        ts = _event_ts(obj)
        any_ts = any_ts or ts is not None
        native_id = native_id or obj['session_id']
        kind = obj['type']
        if kind == 'system':
            if isinstance(obj.get('model'), str) and obj['model']:
                model = obj['model']
            if isinstance(obj.get('cwd'), str) and obj['cwd']:
                meta.setdefault('cwd', obj['cwd'])
        elif kind == 'user':
            close()
            text = _blocks_text(obj['message'])
            if text.strip():
                goal = goal or text.strip()
                timeline.add(ts, 'user.message', 'user', {'text': preview(text)})
        elif kind == 'assistant':
            text = _blocks_text(obj['message'])
            if text:
                open_call(ts)['text'].append(text)
        elif kind == 'tool_call':
            cid = obj['call_id']
            name, args, result = tool_parts(obj['tool_call'])
            if obj.get('subtype') == 'started' or cid not in open_tools:
                if cid in open_tools:
                    continue  # a repeated started event
                call = open_call(ts)
                call['tools'].append(name)
                open_tools[cid] = name
                timeline.add(ts, 'tool.before', name, {'arguments': bounded(args), 'source': SOURCE},
                             call_id=cid, parent_call_id=call['id'])
            if obj.get('subtype') == 'completed':
                close()
                open_tools.pop(cid, None)
                text, failed = tool_outcome(result)
                payload = {'result': preview(text), 'result_chars': text_length(text), 'success': not failed, 'source': SOURCE}
                edit = file_edit(name, args, result)
                if edit and not failed:
                    payload['file_edit'] = edit
                if failed:
                    payload['error'] = preview(text, 500)
                timeline.add(ts, 'tool.error' if failed else 'tool.after', name, payload, call_id=cid,
                             error=tool_error(text) if failed else None)
        elif kind == 'result':
            close()
            result_obj = obj
            usage = normalize_usage(obj.get('usage'))
            if usage:
                meta['usage_total'] = json.dumps(usage, sort_keys=True)
            for key in ('duration_ms', 'duration_api_ms'):
                if type(obj.get(key)) is int:
                    meta[key] = str(obj[key])
            if isinstance(obj.get('request_id'), str):
                meta['request_id'] = obj['request_id']
    close()
    if not timeline.items:
        return None
    for cid, name in open_tools.items():
        timeline.add(None, 'tool.incomplete', name, {'source': SOURCE}, call_id=cid)
    failed = bool(result_obj and (result_obj.get('is_error') or result_obj.get('subtype') == 'error'))
    status = 'interrupted' if open_tools or result_obj is None else 'failed' if failed else 'completed'
    final = {'source': SOURCE}
    if failed and isinstance(result_obj.get('result'), str):
        final['error'] = preview(result_obj['result'], 500)
    timeline.add(None, {'completed': 'agent.completed', 'failed': 'agent.failed',
                        'interrupted': 'agent.interrupted'}[status], SOURCE, final)
    start = {'source': SOURCE, 'session_id': native_id}
    if goal:
        start['goal'] = {'id': 'g1', 'text': preview(goal, 500)}
    timeline.items.insert(0, {'ts': None, 'kind': 'agent.start', 'name': SOURCE, 'call_id': None,
                              'parent_call_id': None, 'payload': start})
    if not any_ts:
        _spread(timeline.items, path, result_obj)
        meta['timing'] = 'approximate: stream-json has no timestamps; events are spread over duration_ms in file order'
    meta['model'] = model
    if goal:
        meta['title'] = preview(goal.splitlines()[0], 120)
    if skipped:
        meta['skipped_lines'] = str(skipped)
    native = native_id or str(path)
    meta['native_session_id'] = native
    return {'id': stable_session_id(SOURCE, f'{native}:{path.name}'), 'events': timeline.events(), 'metadata': meta,
            'status': status}


def _spread(items, path, result_obj):
    """Give timestamp-less events evenly spaced times that end at the file's mtime."""
    end = os.path.getmtime(path)
    duration = result_obj.get('duration_ms') if isinstance(result_obj, dict) else None
    span = duration / 1000.0 if type(duration) is int and duration > 0 else 0.0
    start, n = end - span, len(items)
    for i, e in enumerate(items):
        e['ts'] = start + (span * i / (n - 1) if n > 1 else 0.0)


# ---------------------------------------------------------------- IDE state.vscdb (undocumented)

def default_db_paths(env=None, platform=None):
    """Where Cursor keeps its global state.vscdb on each OS (not documented by Cursor)."""
    env = os.environ if env is None else env
    platform = platform or sys.platform
    home = Path(env.get('HOME') or Path.home())
    if platform == 'darwin':
        base = home / 'Library' / 'Application Support' / 'Cursor'
    elif platform.startswith('win'):
        base = Path(env.get('APPDATA') or home / 'AppData' / 'Roaming') / 'Cursor'
    else:
        base = Path(env.get('XDG_CONFIG_HOME') or home / '.config') / 'Cursor'
    return [base / 'User' / 'globalStorage' / 'state.vscdb']


def _connect(path):
    """Read-only connection; Cursor's database is never written."""
    return sqlite3.connect(f'file:{quote(str(Path(path).resolve()))}?mode=ro', uri=True, timeout=2.0)


def looks_like_db(path):
    try:
        with open(path, 'rb') as handle:
            if handle.read(16) != b'SQLite format 3\x00':
                return False
        con = _connect(path)
        try:
            cols = {row[1] for row in con.execute("PRAGMA table_info('cursorDiskKV')")}
            if not {'key', 'value'} <= cols:
                return False
            return con.execute("SELECT 1 FROM cursorDiskKV WHERE key LIKE 'composerData:%' LIMIT 1").fetchone() is not None
        finally:
            con.close()
    except (OSError, sqlite3.Error):
        return False


def _load(raw):
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8', 'replace')
    try:
        value = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def composer_supported(data, any_schema=False):
    """The version check: a known `_v` and the fields this parser reads."""
    if not isinstance(data, dict) or not isinstance(data.get('composerId'), str):
        return False
    if not (isinstance(data.get('fullConversationHeadersOnly'), list) or isinstance(data.get('conversation'), list)):
        return False
    return any_schema or data.get('_v') in KNOWN_COMPOSER_VERSIONS


def _bubbles(con, data):
    cid = data['composerId']
    if isinstance(data.get('fullConversationHeadersOnly'), list):
        for header in data['fullConversationHeadersOnly'][:MAX_BUBBLES]:
            bid = header.get('bubbleId') if isinstance(header, dict) else None
            if not isinstance(bid, str):
                continue
            row = con.execute('SELECT value FROM cursorDiskKV WHERE key = ?', (f'bubbleId:{cid}:{bid}',)).fetchone()
            bubble = _load(row[0]) if row else None
            if bubble is not None:
                yield bubble
    else:
        for bubble in data['conversation'][:MAX_BUBBLES]:
            if isinstance(bubble, dict):
                yield bubble


def _parse_composer(con, data, path):
    timeline = Timeline()
    cid = data['composerId']
    created = _ms(data.get('createdAt'))
    meta = {'source': IDE_SOURCE, 'path': str(path), 'cursor_schema_version': str(data.get('_v')),
            'format_note': 'read from Cursor IDE state.vscdb, an undocumented private store'}
    if isinstance(data.get('name'), str) and data['name']:
        meta['composer_name'] = preview(data['name'], 120)
    goal, models, current, calls, open_tools, count = None, [], None, 0, 0, 0
    last, last_model = created, 'cursor'

    def close():
        nonlocal current
        if current is None:
            return
        model = current['model']
        base = {'model': model, 'source': IDE_SOURCE}
        timeline.add(current['start'], 'llm.before', model, dict(base), call_id=current['id'])
        after = dict(base)
        if current['usage']:
            after['usage'] = current['usage']
        if current['text']:
            after['text'] = preview('\n'.join(current['text']))
        if current['tools']:
            after['tool_calls'] = current['tools']
        timeline.add(current['end'], 'llm.after', model, after, call_id=current['id'])
        models.append(model)
        current = None

    for bubble in _bubbles(con, data):
        count += 1
        timing = bubble.get('timingInfo') if isinstance(bubble.get('timingInfo'), dict) else {}
        start = _ms(timing.get('clientStartTime')) or _ms(timing.get('clientRpcSendTime')) or _ms(bubble.get('createdAt'))
        end = _ms(timing.get('clientEndTime')) or _ms(timing.get('clientSettleTime')) or start
        start = start if start is not None else last
        end = end if end is not None else start
        kind = bubble.get('type')
        text = bubble.get('text') if isinstance(bubble.get('text'), str) else ''
        if kind == 1:
            close()
            if text.strip():
                goal = goal or text.strip()
                timeline.add(start, 'user.message', 'user', {'text': preview(text)})
        elif kind == 2:
            info = bubble.get('modelInfo') if isinstance(bubble.get('modelInfo'), dict) else {}
            model = info.get('modelName') if isinstance(info.get('modelName'), str) and info['modelName'] else last_model
            last_model = model
            if current is None:
                calls += 1
                current = {'id': f'cursor-ide-{cid}-{calls}', 'start': last if last is not None else start, 'end': end,
                           'text': [], 'tools': [], 'usage': None, 'model': model}
            current['end'] = max(end, current['end']) if end is not None and current['end'] is not None else end
            usage = normalize_usage(bubble.get('tokenCount'))
            if usage:
                current['usage'] = usage if current['usage'] is None else {
                    k: current['usage'].get(k, 0) + usage.get(k, 0) for k in set(current['usage']) | set(usage)}
            if text:
                current['text'].append(text)
            tool = bubble.get('toolFormerData') if isinstance(bubble.get('toolFormerData'), dict) else None
            if tool:
                name = tool.get('name') if isinstance(tool.get('name'), str) and tool['name'] else 'tool'
                tid = tool.get('toolCallId') if isinstance(tool.get('toolCallId'), str) else f'{current["id"]}-tool'
                raw = tool.get('rawArgs', tool.get('params'))
                args = _load(raw) if isinstance(raw, (str, bytes)) else raw
                args = args if args is not None else (preview(raw) if isinstance(raw, str) else {})
                parent = current['id']
                current['tools'].append(name)
                current['end'] = start  # the response ends when it asks for the tool; the tool runs start..end
                close()
                timeline.add(start, 'tool.before', name, {'arguments': bounded(args), 'source': IDE_SOURCE},
                             call_id=tid, parent_call_id=parent)
                status = tool.get('status')
                result = tool.get('result')
                parsed = _load(result) if isinstance(result, (str, bytes)) else result
                rtext = (json.dumps(parsed, ensure_ascii=False, default=str) if parsed is not None
                         else (result if isinstance(result, str) else ''))
                if status in ('completed', 'error', 'cancelled', 'rejected'):
                    failed = status != 'completed' or (isinstance(parsed, dict) and 'error' in parsed)
                    payload = {'result': preview(rtext), 'result_chars': text_length(rtext), 'success': not failed,
                               'status': status, 'source': IDE_SOURCE}
                    edit = file_edit({'edit_file': 'edit', 'write_file': 'write', 'delete_file': 'delete',
                                      'search_replace': 'edit'}.get(name, name), args, None)
                    if edit and not failed:
                        payload['file_edit'] = edit
                    if failed:
                        payload['error'] = preview(rtext or f'Tool {status}', 500)
                    timeline.add(end, 'tool.error' if failed else 'tool.after', name, payload, call_id=tid,
                                 error=tool_error(rtext or f'Tool {status}') if failed else None)
                else:
                    open_tools += 1
                    timeline.add(end, 'tool.incomplete', name, {'status': status if isinstance(status, str) else None,
                                                                'source': IDE_SOURCE}, call_id=tid)
        if end is not None:
            last = end if last is None else max(last, end)
    close()
    if goal is None and not models:
        return None
    last_ts = max((e['ts'] for e in timeline.items if e['ts'] is not None), default=created)
    start_payload = {'source': IDE_SOURCE, 'session_id': cid}
    if goal:
        start_payload['goal'] = {'id': 'g1', 'text': preview(goal, 500)}
    first = min((e['ts'] for e in timeline.items if e['ts'] is not None), default=created)
    timeline.items.insert(0, {'ts': created if created is not None and (first is None or created <= first) else first,
                              'kind': 'agent.start', 'name': IDE_SOURCE, 'call_id': None, 'parent_call_id': None,
                              'payload': start_payload})
    status = 'interrupted' if open_tools else 'completed'
    timeline.add(last_ts, f'agent.{status}', IDE_SOURCE, {'source': IDE_SOURCE})
    if models:
        meta['model'] = max(sorted(set(models)), key=models.count)
    if goal:
        meta['title'] = preview(goal.splitlines()[0], 120)
    meta['native_session_id'] = cid
    meta['source_fingerprint'] = f"{data.get('lastUpdatedAt')}:{count}"
    return {'id': stable_session_id(IDE_SOURCE, cid), 'events': timeline.events(), 'metadata': meta, 'status': status}


def parse_all(path, env=None):
    """Yield one session per supported composer; yield ('unsupported', composer id) for the rest."""
    env = os.environ if env is None else env
    any_schema = env.get(ANY_SCHEMA_ENV) == '1'
    con = _connect(path)
    try:
        rows = con.execute("SELECT key, value FROM cursorDiskKV WHERE key LIKE 'composerData:%' ORDER BY key")
        for key, raw in rows.fetchall():
            data = _load(raw)
            if not composer_supported(data, any_schema):
                yield 'unsupported', key.split(':', 1)[1]
                continue
            session = _parse_composer(con, data, path)
            yield ('session', session) if session else ('empty', data['composerId'])
    finally:
        con.close()


stream = SimpleNamespace(SOURCE=SOURCE, looks_like=looks_like, parse=parse)
ide = SimpleNamespace(SOURCE=IDE_SOURCE, looks_like=lambda obj: False, looks_like_db=looks_like_db, parse_all=parse_all)
