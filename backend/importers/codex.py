"""Codex CLI rollouts (~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl) as traces.

Codex logs response items (messages, function calls, reasoning) and a `token_count` event
after each model response. A model call therefore runs from the last input (user message,
tool output or previous response) to its `token_count`; tool calls made in that response are
its children. Reasoning content is never imported. Text is kept as bounded previews.
"""
import json
import re

from .common import Timeline, bounded, parse_ts, preview, read_jsonl, stable_session_id, text_length, tool_error

SOURCE = 'codex'
LINE_TYPES = {'session_meta', 'response_item', 'event_msg', 'turn_context', 'compacted'}
EXIT_CODE = re.compile(r'^Exit code:\s*(-?\d+)')


def looks_like(obj):
    return obj.get('type') in LINE_TYPES and isinstance(obj.get('payload'), dict)


def normalize_usage(usage):
    """OpenAI usage: input includes cached tokens and output includes reasoning tokens."""
    if not isinstance(usage, dict):
        return None
    num = {k: v if type(v) is int and v >= 0 else 0 for k, v in usage.items()}
    inp, out = num.get('input_tokens', 0), num.get('output_tokens', 0)
    return {'input_tokens': inp, 'output_tokens': out, 'total_tokens': num.get('total_tokens') or inp + out,
            'cached_tokens': num.get('cached_input_tokens', 0), 'cache_read_input_tokens': num.get('cached_input_tokens', 0),
            'reasoning_tokens': num.get('reasoning_output_tokens', 0)}


def _arguments(raw):
    if isinstance(raw, str):
        try:
            return bounded(json.loads(raw))
        except ValueError:
            return preview(raw)
    return bounded(raw)


def _tool_outcome(raw):
    """Return (text, failed) from a function_call_output, reading exit codes when present."""
    text, failed = raw, False
    if isinstance(raw, dict):
        text = raw.get('content', raw)
        failed = raw.get('success') is False
    if isinstance(text, str):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and 'output' in parsed:
            code = (parsed.get('metadata') or {}).get('exit_code') if isinstance(parsed.get('metadata'), dict) else None
            failed = failed or (type(code) is int and code != 0)
            text = parsed['output']
        elif (match := EXIT_CODE.match(text)):
            failed = failed or int(match.group(1)) != 0
    return text, failed


def parse(path):
    timeline = Timeline()
    meta = {'source': SOURCE, 'path': str(path)}
    native_id, goal, model = None, None, 'codex'
    input_ts = None          # when the next model call starts
    current = None           # open model call: {'id', 'start', 'end', 'text', 'tools'}
    calls = 0
    last_total = None
    open_tools = {}          # call_id -> name
    aborted = False          # the latest turn ended in turn_aborted; a later model call clears it
    skipped = 0
    last_ts = None
    models = []

    def open_call(ts):
        nonlocal current, calls
        if current is None:
            calls += 1
            current = {'id': f'codex-response-{calls}', 'start': input_ts if input_ts is not None else ts,
                       'end': ts, 'text': [], 'tools': []}
        return current

    def close_call(ts, usage=None):
        nonlocal current, input_ts, aborted
        if current is None:
            return
        aborted = False  # a model call finished after any earlier abort, so that turn went on
        end = ts if ts is not None else current['end']
        base = {'model': model, 'source': SOURCE}
        timeline.add(current['start'], 'llm.before', model, dict(base), call_id=current['id'])
        after = dict(base)
        if usage:
            after['usage'] = usage
        if current['text']:
            after['text'] = preview('\n'.join(current['text']))
        if current['tools']:
            after['tool_calls'] = current['tools']
        timeline.add(end, 'llm.after', model, after, call_id=current['id'])
        models.append(model)
        current, input_ts = None, end

    for _, obj in read_jsonl(path):
        if '_skipped' in obj:
            skipped += obj['_skipped']
            continue
        if not looks_like(obj):
            continue
        ts = parse_ts(obj.get('timestamp'))
        if ts is not None:
            last_ts = ts if last_ts is None else max(last_ts, ts)
        kind, p = obj['type'], obj['payload']
        ptype = p.get('type')
        if kind == 'session_meta':
            native_id = native_id or p.get('id')
            for key in ('cwd', 'cli_version', 'originator', 'model_provider'):
                if isinstance(p.get(key), str) and p[key]:
                    meta.setdefault(key, p[key])
            if isinstance(p.get('git'), dict) and isinstance(p['git'].get('branch'), str):
                meta.setdefault('git_branch', p['git']['branch'])
        elif kind == 'turn_context':
            if isinstance(p.get('model'), str) and p['model']:
                model = p['model']
        elif kind == 'event_msg' and ptype == 'user_message':
            close_call(None)
            text = p.get('message') if isinstance(p.get('message'), str) else ''
            if text.strip():
                goal = goal or text.strip()
                timeline.add(ts, 'user.message', 'user', {'text': preview(text)})
            input_ts = ts
        elif kind == 'event_msg' and ptype == 'token_count':
            info = p.get('info')
            if not isinstance(info, dict):
                continue
            total = info.get('total_token_usage')
            if total is not None and total == last_total:
                continue  # Codex repeats identical token_count events
            last_total = total
            usage = normalize_usage(info.get('last_token_usage'))
            if current is None:
                open_call(ts)
            close_call(ts, usage)
        elif kind == 'event_msg' and ptype == 'turn_aborted':
            close_call(None)
            aborted = True  # after close_call, which clears the flag for calls that did finish
            timeline.add(ts, 'turn.aborted', 'user', {'reason': preview(p.get('reason'), 200)})
        elif kind == 'compacted':
            timeline.add(ts, 'context.compacted', SOURCE, {'summary_preview': preview(p.get('message'))})
        elif kind == 'response_item' and ptype == 'message' and p.get('role') == 'assistant':
            call = open_call(ts)
            call['end'] = ts if ts is not None else call['end']
            call['text'].extend(c.get('text', '') for c in p.get('content') or [] if isinstance(c, dict) and c.get('text'))
        elif kind == 'response_item' and ptype == 'reasoning':
            call = open_call(ts)
            call['end'] = ts if ts is not None else call['end']
        elif kind == 'response_item' and ptype in ('function_call', 'custom_tool_call', 'local_shell_call'):
            call = open_call(ts)
            call['end'] = ts if ts is not None else call['end']
            cid = p.get('call_id') or p.get('id') or f'{call["id"]}-tool-{len(call["tools"])}'
            name = p.get('name') or ('shell' if ptype == 'local_shell_call' else 'tool')
            raw = p.get('arguments', p.get('input', p.get('action', {})))
            call['tools'].append(name)
            open_tools[cid] = name
            timeline.add(ts, 'tool.before', name, {'arguments': _arguments(raw), 'source': SOURCE},
                         call_id=cid, parent_call_id=call['id'])
        elif kind == 'response_item' and ptype in ('function_call_output', 'custom_tool_call_output'):
            close_call(None)  # a response without token_count ends at its last item, not after the tool ran
            cid = p.get('call_id')
            name = open_tools.pop(cid, 'tool')
            text, failed = _tool_outcome(p.get('output'))
            payload = {'result': preview(text), 'result_chars': text_length(text), 'success': not failed, 'source': SOURCE}
            if failed:
                payload['error'] = preview(text, 500)
            timeline.add(ts, 'tool.error' if failed else 'tool.after', name, payload, call_id=cid,
                         error=tool_error(text) if failed else None)
            input_ts = ts
    close_call(None)
    if not timeline.items:
        return None
    for cid, name in open_tools.items():
        timeline.add(last_ts, 'tool.incomplete', name, {'source': SOURCE}, call_id=cid)
    first_ts = min((e['ts'] for e in timeline.items if e['ts'] is not None), default=last_ts)
    start = {'source': SOURCE, 'session_id': native_id}
    if goal:
        start['goal'] = {'id': 'g1', 'text': preview(goal, 500)}
    timeline.items.insert(0, {'ts': first_ts, 'kind': 'agent.start', 'name': SOURCE, 'call_id': None,
                              'parent_call_id': None, 'payload': start})
    status = 'interrupted' if open_tools else 'cancelled' if aborted else 'completed'
    final = {'completed': 'agent.completed', 'cancelled': 'agent.cancelled', 'interrupted': 'agent.interrupted'}[status]
    timeline.add(last_ts, final, SOURCE, {'source': SOURCE})
    if models:
        # Most-used model; ties go to the one seen first. max() over a set would break ties by
        # string-hash order, which changes per process, so a re-import could store another model.
        meta['model'] = max(dict.fromkeys(models), key=models.count)
    if goal:
        meta['title'] = preview(goal.splitlines()[0], 120)
    if skipped:
        meta['skipped_lines'] = str(skipped)
    native = native_id or str(path)
    meta['native_session_id'] = native
    return {'id': stable_session_id(SOURCE, native), 'events': timeline.events(), 'metadata': meta, 'status': status}
