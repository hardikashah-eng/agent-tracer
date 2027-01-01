"""Gemini CLI logs as traces: session recordings, `/chat save` checkpoints and headless stream-json.

Formats, confirmed against github.com/google-gemini/gemini-cli (packages/core/src/services/
chatRecordingService.ts and chatRecordingTypes.ts, core/logger.ts, output/types.ts):

* Session recording, `~/.gemini/tmp/<project>/chats/session-<time>-<id>.jsonl` (subagents in
  `chats/<parent session>/<id>.jsonl`). An append-only log: a metadata line
  (`sessionId`, `projectHash`, `startTime`...), full message records (`id`, `timestamp`,
  `type` user|gemini|info|error|warning, `content`; gemini messages add `toolCalls`,
  `tokens`, `model`, `thoughts`) that are appended again whenever they change, `$patch`,
  `$set` and `$rewindTo` records. Gemini CLI replays it as "last record per id wins", and so
  does this parser. Older releases wrote one `session-*.json` document with `messages`.
* Checkpoint, `~/.gemini/tmp/<project>/checkpoint-<tag>.json`: `{"history": [Content]}` (or a
  bare list in older releases) in Gemini API shape; it has no timestamps or token counts.
* Headless `gemini -p ... --output-format stream-json`: JSONL events init, message,
  tool_use, tool_result, error, result.

Thoughts are never imported (only their token count). Text is kept as bounded previews.
"""
import json
import os
from types import SimpleNamespace

from .common import Timeline, bounded, parse_ts, preview, read_jsonl, stable_session_id, text_length, tool_error

SOURCE = 'gemini-cli'
STREAM_SOURCE = 'gemini-cli-stream'
CHECKPOINT_SOURCE = 'gemini-checkpoint'
MESSAGE_TYPES = {'user', 'gemini', 'info', 'error', 'warning'}
DONE, FAILED = {'success'}, {'error', 'cancelled'}
MAX_DOCUMENT_BYTES = 64 * 1024 * 1024
EDIT_TOOLS = {'replace', 'write_file', 'edit', 'smart_edit'}


# ---------------------------------------------------------------- content helpers

def _parts(content):
    """PartListUnion (str | Part | [str | Part]) as a list of dict parts."""
    if content is None:
        return []
    items = content if isinstance(content, list) else [content]
    return [{'text': p} if isinstance(p, str) else p for p in items if isinstance(p, (str, dict))]


def _text(content):
    """Visible text of a PartListUnion; thought parts and binary data are left out."""
    return '\n'.join(p['text'] for p in _parts(content)
                     if isinstance(p.get('text'), str) and not p.get('thought')).strip()


def _response_text(result):
    """Tool output from functionResponse parts (`{"output": ...}` or `{"error": ...}`)."""
    out, error = [], None
    for part in _parts(result):
        fr = part.get('functionResponse')
        if isinstance(fr, dict):
            resp = fr.get('response')
            if isinstance(resp, dict):
                if isinstance(resp.get('error'), str):
                    error = resp['error']
                    out.append(resp['error'])
                elif 'output' in resp:
                    out.append(resp['output'] if isinstance(resp['output'], str) else json.dumps(resp['output'], default=str))
                else:
                    out.append(json.dumps(resp, ensure_ascii=False, default=str))
            elif resp is not None:
                out.append(str(resp))
        elif isinstance(part.get('text'), str) and not part.get('thought'):
            out.append(part['text'])
    return '\n'.join(out), error


def _num(value):
    return value if type(value) is int and value >= 0 else 0


def normalize_usage(tokens):
    """Gemini usageMetadata: prompt (input) includes cached tokens; thoughts are billed as output."""
    if not isinstance(tokens, dict):
        return None
    inp, out, cached = _num(tokens.get('input')), _num(tokens.get('output')), _num(tokens.get('cached'))
    thoughts, tool = _num(tokens.get('thoughts')), _num(tokens.get('tool'))
    total = _num(tokens.get('total')) or inp + tool + out + thoughts
    return {'input_tokens': inp + tool, 'output_tokens': out + thoughts, 'total_tokens': total,
            'cached_tokens': cached, 'cache_read_input_tokens': cached, 'uncached_input_tokens': max(inp - cached, 0) + tool,
            'reasoning_tokens': thoughts, 'tool_use_prompt_tokens': tool}


def _file_edit(name, args, display):
    """A short, content-free record of a file change from a FileDiff result or an edit tool's args."""
    if isinstance(display, dict) and 'fileDiff' in display:
        edit = {'path': display.get('filePath') or display.get('fileName'), 'new_file': bool(display.get('isNewFile'))}
        stat = display.get('diffStat')
        if isinstance(stat, dict):
            edit.update({k: _num(stat.get(f'model_{k}')) for k in ('added_lines', 'removed_lines')})
        return edit
    if name in EDIT_TOOLS and isinstance(args, dict) and isinstance(args.get('file_path'), str):
        return {'path': args['file_path']}
    return None


# ---------------------------------------------------------------- session recordings

def looks_like(obj):
    """A session JSONL line: metadata, a message record, or a $set/$patch/$rewindTo record."""
    if isinstance(obj.get('sessionId'), str) and isinstance(obj.get('projectHash'), str):
        return True
    if isinstance(obj.get('$set'), dict) or isinstance(obj.get('$patch'), dict) or isinstance(obj.get('$rewindTo'), str):
        return True
    return (obj.get('type') in MESSAGE_TYPES and isinstance(obj.get('id'), str) and 'content' in obj
            and 'sessionId' not in obj and 'payload' not in obj)


def looks_like_document(doc):
    """Legacy single-document session (`session-*.json`)."""
    return (isinstance(doc, dict) and isinstance(doc.get('sessionId'), str)
            and isinstance(doc.get('messages'), list))


class _Replay:
    """Rebuild the conversation the way Gemini CLI's loader does: the last record per id wins."""

    def __init__(self):
        self.meta, self.messages = {}, {}
        self.first_seen = {}     # message id -> first timestamp
        self.tool_first = {}     # tool call id -> first timestamp (when it was scheduled)
        self.rewinds = 0

    def _note(self, msg):
        ts = parse_ts(msg.get('timestamp'))
        self.first_seen.setdefault(msg['id'], ts)
        for tc in msg.get('toolCalls') or []:
            if isinstance(tc, dict) and isinstance(tc.get('id'), str):
                self.tool_first.setdefault(tc['id'], parse_ts(tc.get('timestamp')))

    def message(self, msg):
        self._note(msg)
        self.messages[msg['id']] = msg

    def _patch(self, patch):
        existing = self.messages.get(patch.get('id'))
        if not existing:
            return
        if 'content' in patch:
            existing['content'] = patch['content']
        if isinstance(patch.get('toolCalls'), list) and existing.get('type') == 'gemini':
            for tcp in patch['toolCalls']:
                for tc in existing.get('toolCalls') or []:
                    if isinstance(tcp, dict) and isinstance(tc, dict) and tc.get('id') == tcp.get('id') and 'result' in tcp:
                        tc['result'] = tcp['result']

    def record(self, obj):
        if isinstance(obj.get('$rewindTo'), str):
            self.rewinds += 1
            ids = list(self.messages)
            cut = ids.index(obj['$rewindTo']) if obj['$rewindTo'] in self.messages else 0
            for mid in ids[cut:]:
                del self.messages[mid]
        elif isinstance(obj.get('$patch'), dict):
            p = obj['$patch']
            if isinstance(p.get('id'), str):
                self._patch(p)
            for update in p.get('updates') or []:
                if isinstance(update, dict) and isinstance(update.get('id'), str):
                    self._patch(update)
            for rid in p.get('removeIds') or []:
                if isinstance(rid, str):
                    self.messages.pop(rid, None)
            if isinstance(p.get('orderIds'), list):
                ordered = [i for i in p['orderIds'] if isinstance(i, str) and i in self.messages]
                rest = [i for i in self.messages if i not in set(ordered)]
                self.messages = {i: self.messages[i] for i in [*rest, *ordered]}
        elif isinstance(obj.get('id'), str) and obj.get('type') in MESSAGE_TYPES:
            self.message(obj)
        elif isinstance(obj.get('$set'), dict):
            update = dict(obj['$set'])
            if isinstance(update.get('messages'), list):
                self.messages.clear()
                for msg in update.pop('messages'):
                    if isinstance(msg, dict) and isinstance(msg.get('id'), str):
                        self.message(msg)
            self.meta.update(update)
        elif isinstance(obj.get('sessionId'), str) and isinstance(obj.get('projectHash'), str):
            update = dict(obj)
            for msg in update.pop('messages', None) or []:
                if isinstance(msg, dict) and isinstance(msg.get('id'), str):
                    self.message(msg)
            self.meta.update(update)


def _session_from_replay(replay, path, skipped=0):
    meta_in = replay.meta
    native_id = meta_in.get('sessionId')
    messages = [m for m in replay.messages.values() if isinstance(m, dict)]
    if not native_id or not any(m.get('type') in ('user', 'gemini') for m in messages):
        return None
    timeline = Timeline()
    meta = {'source': SOURCE, 'path': str(path)}
    if isinstance(meta_in.get('projectHash'), str):
        meta['project_hash'] = meta_in['projectHash']
    if isinstance(meta_in.get('summary'), str) and meta_in['summary']:
        meta['summary'] = preview(meta_in['summary'], 500)
    if meta_in.get('kind') == 'subagent':
        meta['kind'] = 'subagent'
        sub = meta_in.get('subagentMetadata') if isinstance(meta_in.get('subagentMetadata'), dict) else {}
        for key, field in (('agent_name', 'agentName'), ('parent_session_id', 'parentSessionId'),
                           ('parent_call_id', 'parentCallId'), ('terminate_reason', 'terminateReason')):
            if isinstance(sub.get(field), str) and sub[field]:
                meta[key] = sub[field]
    if replay.rewinds:
        meta['rewinds'] = str(replay.rewinds)
    goal, models, open_tools = None, [], 0
    last_input = parse_ts(meta_in.get('startTime'))
    ended_on_error = False
    for msg in messages:
        mtype, mid = msg.get('type'), msg['id']
        ts = replay.first_seen.get(mid) or parse_ts(msg.get('timestamp'))
        if mtype == 'user':
            text = _text(msg.get('content'))
            if text:
                goal = goal or text
                timeline.add(ts, 'user.message', 'user', {'text': preview(text)})
            last_input, ended_on_error = ts, False
        elif mtype == 'gemini':
            model = msg.get('model') if isinstance(msg.get('model'), str) and msg['model'] else 'gemini'
            models.append(model)
            base = {'model': model, 'source': SOURCE}
            if meta.get('kind') == 'subagent':
                base['sidechain'] = True
            timeline.add(last_input if last_input is not None else ts, 'llm.before', model, dict(base), call_id=mid)
            after = dict(base)
            usage = normalize_usage(msg.get('tokens'))
            if usage:
                after['usage'] = usage
            text = _text(msg.get('content'))
            if text:
                after['text'] = preview(text)
            tools = [tc for tc in msg.get('toolCalls') or [] if isinstance(tc, dict) and isinstance(tc.get('id'), str)]
            if tools:
                after['tool_calls'] = [tc.get('name') or 'tool' for tc in tools]
            timeline.add(ts, 'llm.after', model, after, call_id=mid)
            last_input, ended_on_error = ts, False
            for tc in tools:
                tid, name = tc['id'], tc.get('name') or 'tool'
                start = replay.tool_first.get(tid) or ts
                start = max(start, ts) if start is not None and ts is not None else start
                args = tc.get('args') if isinstance(tc.get('args'), dict) else {}
                before = {'arguments': bounded(args), 'source': SOURCE}
                if isinstance(tc.get('agentId'), str):
                    before['agent_id'] = tc['agentId']
                timeline.add(start, 'tool.before', name, before, call_id=tid, parent_call_id=mid)
                status = tc.get('status')
                end = parse_ts(tc.get('timestamp')) or start
                end = max(end, start) if start is not None else end
                if status in DONE or status in FAILED:
                    text, error = _response_text(tc.get('result'))
                    if not text and isinstance(tc.get('resultDisplay'), str):
                        text = tc['resultDisplay']
                    failed = status in FAILED or error is not None
                    payload = {'result': preview(text), 'result_chars': text_length(text), 'success': not failed,
                               'status': status, 'source': SOURCE}
                    edit = _file_edit(name, args, tc.get('resultDisplay'))
                    if edit and not failed:
                        payload['file_edit'] = edit
                    if failed:
                        message = error or text or f'Tool {status}'
                        payload['error'] = preview(message, 500)
                    timeline.add(end, 'tool.error' if failed else 'tool.after', name, payload, call_id=tid,
                                 error=tool_error(error or text or f'Tool {status}') if failed else None)
                    if end is not None:
                        last_input = end if last_input is None else max(last_input, end)
                else:
                    open_tools += 1
                    timeline.add(None, 'tool.incomplete', name, {'status': status if isinstance(status, str) else None,
                                                                 'source': SOURCE}, call_id=tid)
        elif mtype in ('error', 'warning', 'info'):
            text = _text(msg.get('content'))
            kind = 'agent.error' if mtype == 'error' else f'agent.{mtype}'
            event = timeline.add(ts, kind, SOURCE, {'message': preview(text, 500), 'source': SOURCE})
            if mtype == 'error':
                event['error'] = {'type': 'agent_error', 'message': preview(text, 500) or 'Gemini CLI reported an error',
                                  'retryable': None}
                ended_on_error = True
    known = [e['ts'] for e in timeline.items if e['ts'] is not None]
    last_ts = max([*known, *[t for t in (parse_ts(meta_in.get('lastUpdated')),) if t is not None]], default=None)
    for e in timeline.items:
        if e['kind'] == 'tool.incomplete':
            e['ts'] = last_ts
    first_ts = min(known, default=parse_ts(meta_in.get('startTime')))
    start_payload = {'source': SOURCE, 'session_id': native_id}
    if goal:
        start_payload['goal'] = {'id': 'g1', 'text': preview(goal, 500)}
    timeline.items.insert(0, {'ts': first_ts, 'kind': 'agent.start', 'name': SOURCE, 'call_id': None,
                              'parent_call_id': None, 'payload': start_payload})
    status = 'interrupted' if open_tools else 'failed' if ended_on_error else 'completed'
    final = {'completed': 'agent.completed', 'failed': 'agent.failed', 'interrupted': 'agent.interrupted'}[status]
    timeline.add(last_ts, final, SOURCE, {'source': SOURCE})
    if models:
        meta['model'] = max(sorted(set(models)), key=models.count)
    if goal:
        meta['title'] = preview(goal.splitlines()[0], 120)
    if skipped:
        meta['skipped_lines'] = str(skipped)
    meta['native_session_id'] = native_id
    return {'id': stable_session_id(SOURCE, native_id), 'events': timeline.events(), 'metadata': meta, 'status': status}


def read_document(path, limit=None):
    """Load one JSON document, refusing files over the size limit."""
    limit = MAX_DOCUMENT_BYTES if limit is None else limit
    if os.path.getsize(path) > limit:
        raise ValueError(f'{path} is larger than {limit} bytes')
    with open(path, 'rb') as handle:
        return json.loads(handle.read())


def parse(path):
    """Session recording (JSONL, streamed line by line) or a legacy single-document session."""
    replay, skipped = _Replay(), 0
    if str(path).endswith('.json'):
        doc = read_document(path)
        if not looks_like_document(doc):
            return None
        replay.record(doc)
    else:
        for _, obj in read_jsonl(path):
            if '_skipped' in obj:
                skipped += obj['_skipped']
                continue
            replay.record(obj)
    return _session_from_replay(replay, path, skipped)


# ---------------------------------------------------------------- /chat save checkpoints

def looks_like_checkpoint(doc):
    history = doc.get('history') if isinstance(doc, dict) else doc
    return (isinstance(history, list) and bool(history)
            and all(isinstance(c, dict) and c.get('role') in ('user', 'model') and isinstance(c.get('parts'), list)
                    for c in history[:25]))


def parse_checkpoint(path):
    """Gemini API history with no timestamps: every event is placed at the file's mtime, in order."""
    doc = read_document(path)
    if not looks_like_checkpoint(doc):
        return None
    history = doc.get('history') if isinstance(doc, dict) else doc
    mtime = os.path.getmtime(path)
    timeline = Timeline()
    goal, calls, open_tools = None, 0, {}
    pending = {}  # tool name -> [call ids] for responses that carry no id
    for content in history:
        role, parts = content.get('role'), [p for p in content.get('parts') if isinstance(p, dict)]
        if role == 'model':
            calls += 1
            cid = f'gemini-checkpoint-response-{calls}'
            text = '\n'.join(p['text'] for p in parts if isinstance(p.get('text'), str) and not p.get('thought')).strip()
            fcalls = [p['functionCall'] for p in parts if isinstance(p.get('functionCall'), dict)]
            timeline.add(mtime, 'llm.before', 'gemini', {'model': 'gemini', 'source': CHECKPOINT_SOURCE}, call_id=cid)
            after = {'model': 'gemini', 'source': CHECKPOINT_SOURCE}
            if text:
                after['text'] = preview(text)
            if fcalls:
                after['tool_calls'] = [fc.get('name') or 'tool' for fc in fcalls]
            timeline.add(mtime, 'llm.after', 'gemini', after, call_id=cid)
            for n, fc in enumerate(fcalls):
                name = fc.get('name') or 'tool'
                tid = fc.get('id') if isinstance(fc.get('id'), str) else f'{cid}-tool-{n}'
                open_tools[tid] = name
                pending.setdefault(name, []).append(tid)
                timeline.add(mtime, 'tool.before', name, {'arguments': bounded(fc.get('args') or {}),
                                                          'source': CHECKPOINT_SOURCE}, call_id=tid, parent_call_id=cid)
        elif role == 'user':
            responses = [p['functionResponse'] for p in parts if isinstance(p.get('functionResponse'), dict)]
            for fr in responses:
                name = fr.get('name') or 'tool'
                tid = fr.get('id') if isinstance(fr.get('id'), str) and fr['id'] in open_tools else None
                if tid is None and pending.get(name):
                    tid = next((t for t in pending[name] if t in open_tools), None)
                if tid is None:
                    continue
                open_tools.pop(tid, None)
                text, error = _response_text([{'functionResponse': fr}])
                payload = {'result': preview(text), 'result_chars': text_length(text), 'success': error is None,
                           'source': CHECKPOINT_SOURCE}
                if error is not None:
                    payload['error'] = preview(error, 500)
                timeline.add(mtime, 'tool.error' if error is not None else 'tool.after', name, payload, call_id=tid,
                             error=tool_error(error) if error is not None else None)
            text = '\n'.join(p['text'] for p in parts if isinstance(p.get('text'), str)).strip()
            if text and not responses:
                goal = goal or text
                timeline.add(mtime, 'user.message', 'user', {'text': preview(text)})
    if not timeline.items:
        return None
    for tid, name in open_tools.items():
        timeline.add(mtime, 'tool.incomplete', name, {'source': CHECKPOINT_SOURCE}, call_id=tid)
    tag = path.stem[len('checkpoint-'):] if path.stem.startswith('checkpoint-') else path.stem
    start = {'source': CHECKPOINT_SOURCE, 'session_id': tag}
    if goal:
        start['goal'] = {'id': 'g1', 'text': preview(goal, 500)}
    timeline.items.insert(0, {'ts': mtime, 'kind': 'agent.start', 'name': CHECKPOINT_SOURCE, 'call_id': None,
                              'parent_call_id': None, 'payload': start})
    status = 'interrupted' if open_tools else 'completed'
    timeline.add(mtime, f'agent.{status}', CHECKPOINT_SOURCE, {'source': CHECKPOINT_SOURCE})
    meta = {'source': CHECKPOINT_SOURCE, 'path': str(path), 'checkpoint_tag': tag,
            'timing': 'none: checkpoints carry no timestamps; events are placed at the file time'}
    if goal:
        meta['title'] = preview(goal.splitlines()[0], 120)
    meta['native_session_id'] = f'{path.parent.name}/{tag}'
    return {'id': stable_session_id(CHECKPOINT_SOURCE, f'{path.parent.name}/{path.name}'), 'events': timeline.events(),
            'metadata': meta, 'status': status}


# ---------------------------------------------------------------- headless stream-json

STREAM_TYPES = {'init', 'message', 'tool_use', 'tool_result', 'error', 'result'}


def looks_like_stream(obj):
    kind = obj.get('type')
    if kind == 'init':
        return isinstance(obj.get('session_id'), str) and 'model' in obj and 'subtype' not in obj
    if kind not in STREAM_TYPES or not isinstance(obj.get('timestamp'), str) or 'session_id' in obj:
        return False
    return {'message': 'role', 'tool_use': 'tool_id', 'tool_result': 'tool_id', 'error': 'severity',
            'result': 'status'}[kind] in obj


def parse_stream(path):
    timeline = Timeline()
    meta = {'source': STREAM_SOURCE, 'path': str(path)}
    native_id, goal, model = None, None, 'gemini'
    last_input, current, calls, open_tools, skipped = None, None, 0, {}, 0
    status = None

    def close():
        nonlocal current, last_input
        if current is None:
            return
        after = current['after']
        after['ts'] = current['end']
        if current['text']:
            after['payload']['text'] = preview(''.join(current['text']))
        if current['tools']:
            after['payload']['tool_calls'] = current['tools']
        last_input, current = current['end'], None

    def open_call(ts):
        nonlocal current, calls
        if current is None:
            calls += 1
            cid, base = f'gemini-response-{calls}', {'model': model, 'source': STREAM_SOURCE}
            timeline.add(last_input if last_input is not None else ts, 'llm.before', model, dict(base), call_id=cid)
            # Reserved now so the response sorts before the tool calls it makes; completed in close().
            current = {'id': cid, 'end': ts, 'text': [], 'tools': [],
                       'after': timeline.add(ts, 'llm.after', model, dict(base), call_id=cid)}
        if ts is not None:
            current['end'] = ts
        return current

    for _, obj in read_jsonl(path):
        if '_skipped' in obj:
            skipped += obj['_skipped']
            continue
        if not looks_like_stream(obj):
            continue
        ts, kind = parse_ts(obj.get('timestamp')), obj['type']
        if kind == 'init':
            native_id = native_id or obj['session_id']
            model = obj['model'] if isinstance(obj.get('model'), str) and obj['model'] else model
            last_input = ts
        elif kind == 'message' and obj.get('role') == 'user':
            close()
            text = obj.get('content') if isinstance(obj.get('content'), str) else ''
            if text.strip():
                goal = goal or text.strip()
                timeline.add(ts, 'user.message', 'user', {'text': preview(text)})
            last_input = ts
        elif kind == 'message':
            call = open_call(ts)
            if isinstance(obj.get('content'), str):
                call['text'].append(obj['content'] if obj.get('delta') else ('\n' if call['text'] else '') + obj['content'])
        elif kind == 'tool_use':
            call = open_call(ts)
            tid, name = obj.get('tool_id') or f'{call["id"]}-tool-{len(call["tools"])}', obj.get('tool_name') or 'tool'
            call['tools'].append(name)
            open_tools[tid] = name
            timeline.add(ts, 'tool.before', name, {'arguments': bounded(obj.get('parameters') or {}), 'source': STREAM_SOURCE},
                         call_id=tid, parent_call_id=call['id'])
        elif kind == 'tool_result':
            close()
            tid = obj.get('tool_id')
            name = open_tools.pop(tid, 'tool')
            err = obj.get('error') if isinstance(obj.get('error'), dict) else None
            failed = obj.get('status') == 'error' or err is not None
            text = obj.get('output') if isinstance(obj.get('output'), str) else (err or {}).get('message') or ''
            payload = {'result': preview(text), 'result_chars': text_length(text), 'success': not failed, 'source': STREAM_SOURCE}
            if failed:
                payload['error'] = preview((err or {}).get('message') or text, 500)
            timeline.add(ts, 'tool.error' if failed else 'tool.after', name, payload, call_id=tid,
                         error=tool_error((err or {}).get('message') or text) if failed else None)
            last_input = ts
        elif kind == 'error':
            severity = obj.get('severity') if obj.get('severity') in ('warning', 'error') else 'error'
            timeline.add(ts, f'agent.{severity}', STREAM_SOURCE,
                         {'message': preview(obj.get('message'), 500), 'source': STREAM_SOURCE})
        elif kind == 'result':
            close()
            status = 'failed' if obj.get('status') == 'error' else 'completed'
            stats = obj.get('stats') if isinstance(obj.get('stats'), dict) else {}
            if stats:
                meta['usage_total'] = json.dumps({k: stats[k] for k in ('input_tokens', 'output_tokens', 'cached',
                                                                        'total_tokens', 'duration_ms', 'tool_calls')
                                                  if type(stats.get(k)) is int}, sort_keys=True)
            final = {'source': STREAM_SOURCE}
            if isinstance(obj.get('error'), dict):
                final['error'] = preview(obj['error'].get('message'), 500)
            timeline.add(ts, 'agent.failed' if status == 'failed' else 'agent.completed', STREAM_SOURCE, final)
    close()
    if not timeline.items:
        return None
    last_ts = max((e['ts'] for e in timeline.items if e['ts'] is not None), default=None)
    for tid, name in open_tools.items():
        timeline.add(last_ts, 'tool.incomplete', name, {'source': STREAM_SOURCE}, call_id=tid)
    if open_tools or status is None:  # unanswered tools, or no result event: the run was cut off
        status = 'interrupted'
        timeline.add(last_ts, 'agent.interrupted', STREAM_SOURCE, {'source': STREAM_SOURCE})
    first_ts = min((e['ts'] for e in timeline.items if e['ts'] is not None), default=last_ts)
    start = {'source': STREAM_SOURCE, 'session_id': native_id}
    if goal:
        start['goal'] = {'id': 'g1', 'text': preview(goal, 500)}
    timeline.items.insert(0, {'ts': first_ts, 'kind': 'agent.start', 'name': STREAM_SOURCE, 'call_id': None,
                              'parent_call_id': None, 'payload': start})
    meta['model'] = model
    if goal:
        meta['title'] = preview(goal.splitlines()[0], 120)
    if skipped:
        meta['skipped_lines'] = str(skipped)
    native = native_id or str(path)
    meta['native_session_id'] = native
    return {'id': stable_session_id(STREAM_SOURCE, f'{native}:{path.name}'), 'events': timeline.events(),
            'metadata': meta, 'status': status}


session = SimpleNamespace(SOURCE=SOURCE, looks_like=looks_like, looks_like_document=looks_like_document,
                          document_names=('session-',), parse=parse)
stream = SimpleNamespace(SOURCE=STREAM_SOURCE, looks_like=looks_like_stream, parse=parse_stream)
checkpoint = SimpleNamespace(SOURCE=CHECKPOINT_SOURCE, looks_like=lambda obj: False,
                             looks_like_document=looks_like_checkpoint, document_names=('checkpoint-',),
                             parse=parse_checkpoint)
