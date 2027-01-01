"""Claude Code session transcripts (~/.claude/projects/<project>/<session>.jsonl) as traces.

Each assistant API response becomes an llm call (one `message.id` may span several lines,
one per content block); each `tool_use` block becomes a tool call that ends at the matching
`tool_result`. Thinking blocks are never imported. Text is kept as bounded previews.
"""
from .common import Timeline, bounded, parse_ts, preview, read_jsonl, stable_session_id, text_length, tool_error

SOURCE = 'claude-code'
HEADER_TYPES = {'summary', 'file-history-snapshot'}  # may precede the first line that carries sessionId


def looks_like(obj):
    """Every Claude Code record carries a string type; activity records also carry sessionId."""
    kind = obj.get('type')
    return isinstance(kind, str) and (isinstance(obj.get('sessionId'), str) or kind in HEADER_TYPES)


def _num(value):
    return value if type(value) is int and value >= 0 else 0


def normalize_usage(usage):
    """Anthropic usage to the aliases the UI and advisor read; cached is a subset of input."""
    if not isinstance(usage, dict):
        return None
    fresh, read, write = (_num(usage.get(k)) for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
    output = _num(usage.get('output_tokens'))
    return {'input_tokens': fresh + read + write, 'output_tokens': output, 'total_tokens': fresh + read + write + output,
            'cached_tokens': read, 'cache_read_input_tokens': read, 'cache_creation_input_tokens': write,
            'uncached_input_tokens': fresh}


# Claude Code writes some assistant records itself, with this model: the API error it gave up on
# ('API Error: 529 ...', flagged isApiErrorMessage) and local notes such as 'No response requested.'.
SYNTHETIC_MODEL = '<synthetic>'


def _api_failure(obj, message):
    """The error payload of a record that reports a failed API request, or None.

    Such a record is the failure of the request Claude Code had just sent, not a model response.
    """
    if message.get('model') != SYNTHETIC_MODEL and not obj.get('isApiErrorMessage'):
        return None
    content = message.get('content')
    text = (content if isinstance(content, str) else '\n'.join(
        b.get('text', '') for b in content if isinstance(b, dict) and b.get('type') == 'text')
        if isinstance(content, list) else '').strip()
    if not obj.get('isApiErrorMessage') and not text.startswith('API Error') and 'limit reached' not in text.lower():
        return None
    payload = {'error_type': 'api_error', 'error': preview(text, 500) or 'API request failed', 'success': False}
    code = text[len('API Error:'):].split(maxsplit=1)[:1] if text.startswith('API Error:') else []
    if code and code[0].isdigit() and len(code[0]) == 3:
        payload['status_code'] = int(code[0])
        payload['retryable'] = payload['status_code'] == 429 or payload['status_code'] >= 500
    return payload


def _merge_usage(old, new):
    if old is None:
        return new
    if new is None:
        return old
    return {k: max(old.get(k, 0), new.get(k, 0)) for k in set(old) | set(new)}


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(b.get('text', '') for b in content if isinstance(b, dict) and b.get('type') == 'text')
    return ''


def parse(path):
    """Return {'native_id', 'events', 'metadata', 'status'} or None when the file holds no activity."""
    timeline = Timeline()
    meta = {'source': SOURCE, 'path': str(path)}
    native_id, goal, last_ts, prev_ts = None, None, None, None
    calls = {}          # message.id -> {'start', 'end', 'model', 'usage', 'text', 'tools', 'stop', 'sidechain', 'request'}
    order = []
    tool_starts = {}    # tool_use id -> (message id)
    results = {}        # tool_use id -> (ts, payload, is_error)
    user_events = []
    skipped = 0
    for _, obj in read_jsonl(path):
        if '_skipped' in obj:
            skipped += obj['_skipped']
            continue
        ts = parse_ts(obj.get('timestamp'))
        kind = obj.get('type')
        if kind not in ('user', 'assistant'):
            continue
        native_id = native_id or obj.get('sessionId')
        for key, field in (('cwd', 'cwd'), ('git_branch', 'gitBranch'), ('cli_version', 'version')):
            if isinstance(obj.get(field), str) and obj[field]:
                meta.setdefault(key, obj[field])
        message = obj.get('message') if isinstance(obj.get('message'), dict) else {}
        content = message.get('content')
        sidechain = bool(obj.get('isSidechain'))
        if kind == 'assistant':
            mid = message.get('id') or obj.get('uuid')
            failure = _api_failure(obj, message)
            if not mid or (failure is None and message.get('model') == SYNTHETIC_MODEL):
                continue  # no id, or a local note that no model wrote
            call = calls.get(mid)
            if call is None:
                model = None if failure else message.get('model') or 'claude'  # failures take the model they asked for
                call = calls[mid] = {'start': prev_ts if prev_ts is not None else ts, 'end': ts, 'model': model,
                                     'usage': None, 'text': [], 'tools': [], 'stop': None, 'sidechain': sidechain,
                                     'request': obj.get('requestId'), 'failure': failure}
                order.append(mid)
            call['end'] = ts if ts is not None else call['end']
            call['usage'] = _merge_usage(call['usage'], normalize_usage(message.get('usage')))
            call['stop'] = message.get('stop_reason') or call['stop']
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'text' and block.get('text'):
                    call['text'].append(block['text'])
                elif block.get('type') == 'tool_use' and block.get('id'):
                    call['tools'].append((ts, block))
                    tool_starts[block['id']] = mid
        else:
            blocks = content if isinstance(content, list) else []
            tool_results = [b for b in blocks if isinstance(b, dict) and b.get('type') == 'tool_result']
            for block in tool_results:
                body = block.get('content')
                text = _text_of(body) if not isinstance(body, str) else body
                results[block.get('tool_use_id')] = (ts, text, bool(block.get('is_error')))
            if not tool_results:
                text = _text_of(content)
                if text.strip():
                    if obj.get('isCompactSummary'):
                        user_events.append((ts, 'context.compacted', {'summary_preview': preview(text)}))
                    elif not obj.get('isMeta'):
                        goal = goal or text.strip()
                        user_events.append((ts, 'user.message', {'text': preview(text), 'sidechain': sidechain}))
        if ts is not None:
            prev_ts = ts
            last_ts = ts if last_ts is None else max(last_ts, ts)
    if not order and not user_events:
        return None
    first_ts = min((t for t in [*(c['start'] for c in calls.values()), *(u[0] for u in user_events)] if t is not None), default=None)
    start_payload = {'source': SOURCE, 'session_id': native_id}
    if goal:
        start_payload['goal'] = {'id': 'g1', 'text': preview(goal, 500)}
    timeline.add(first_ts, 'agent.start', SOURCE, start_payload)
    for ts, kind, payload in user_events:
        timeline.add(ts, kind, 'user', payload)
    models = []
    open_tools = 0
    first_model = next((calls[m]['model'] for m in order if not calls[m]['failure']), 'claude')
    for mid in order:
        call = calls[mid]
        if call['failure']:
            call['model'] = models[-1] if models else first_model
            base = {'model': call['model'], 'source': SOURCE, **({'sidechain': True} if call['sidechain'] else {})}
            timeline.add(call['start'], 'llm.before', call['model'], dict(base), call_id=mid)
            payload = dict(base, **call['failure'])
            timeline.add(call['end'], 'llm.error', call['model'], payload, call_id=mid,
                         error={'type': 'api_error', 'message': payload['error'], 'retryable': payload.get('retryable')})
            continue
        models.append(call['model'])
        base = {'model': call['model'], 'source': SOURCE}
        if call['sidechain']:
            base['sidechain'] = True
        timeline.add(call['start'], 'llm.before', call['model'], dict(base), call_id=mid)
        after = dict(base, stop_reason=call['stop'], request_id=call['request'])
        if call['usage']:
            after['usage'] = call['usage']
        if call['text']:
            after['text'] = preview('\n'.join(call['text']))
        if call['tools']:
            after['tool_calls'] = [b.get('name') for _, b in call['tools']]
        timeline.add(call['end'], 'llm.after', call['model'], after, call_id=mid)
        for ts, block in call['tools']:
            tid, name = block['id'], block.get('name') or 'tool'
            timeline.add(ts, 'tool.before', name, {'arguments': bounded(block.get('input', {})), 'source': SOURCE},
                         call_id=tid, parent_call_id=mid)
            if tid in results:
                rts, text, is_error = results[tid]
                payload = {'result': preview(text), 'result_chars': text_length(text), 'success': not is_error, 'source': SOURCE}
                if is_error:
                    payload['error'] = preview(text, 500)
                timeline.add(rts, 'tool.error' if is_error else 'tool.after', name, payload, call_id=tid,
                             error=tool_error(text) if is_error else None)
            else:
                open_tools += 1
                timeline.add(last_ts, 'tool.incomplete', name, {'source': SOURCE}, call_id=tid)
    status = 'interrupted' if open_tools else 'completed'
    timeline.add(last_ts, 'agent.completed' if status == 'completed' else 'agent.interrupted', SOURCE, {'source': SOURCE})
    if models:
        # Most-used model; a tie goes to the one seen first. max() over a set breaks ties in
        # string-hash order, which PYTHONHASHSEED changes per process.
        meta['model'] = max(dict.fromkeys(models), key=models.count)
    if goal:
        meta['title'] = preview(goal.splitlines()[0], 120)
    if skipped:
        meta['skipped_lines'] = str(skipped)
    native = native_id or str(path)
    meta['native_session_id'] = native
    return {'id': stable_session_id(SOURCE, f'{native}:{path.name}'), 'events': timeline.events(), 'metadata': meta, 'status': status}
