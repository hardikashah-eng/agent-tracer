"""Stitch recorded sessions into one trace tree across agents and frameworks.

A session that was called by another agent records the incoming W3C `traceparent` header in
its metadata. Its parent-id names the span of the caller's handoff call (an A2A `message/send`,
a sub-agent tool, an HTTP call to another agent). This module finds that call in whichever
recorded session holds it and hangs the called session under it, so a run that crossed agents
and frameworks reads as one tree. Pure functions over session bodies; nothing is stored.
"""
from __future__ import annotations

import math

from .w3c import AGENT_KEYS, FRAMEWORK_KEYS, call_span_id, session_trace

END_STATUS = {'after': 'ok', 'error': 'error', 'failed': 'error', 'incomplete': 'incomplete', 'cancelled': 'cancelled'}


def _ts(event):
    ts = event.get('ts')
    return float(ts) if type(ts) in (int, float) and math.isfinite(ts) else None


def _label(metadata, keys):
    for key in keys:
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:128]
    return None


def _session_info(body):
    sid = str(body.get('id'))
    metadata = body.get('metadata') if isinstance(body.get('metadata'), dict) else {}
    events = body.get('events') if isinstance(body.get('events'), list) else []
    trace_id, source, parent_span = session_trace(sid, metadata)
    calls, starts = {}, []
    agent = _label(metadata, AGENT_KEYS)
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get('kind'), str):
            continue
        ts = _ts(event)
        if ts is not None:
            starts.append(ts)
        kind, _, phase = event['kind'].partition('.')
        name = event.get('name') if isinstance(event.get('name'), str) else ''
        if agent is None and kind == 'agent' and name:
            agent = name[:128]
        cid = event.get('call_id')
        if not isinstance(cid, str) or not cid:
            continue
        node = calls.get(cid)
        if node is None:
            node = calls[cid] = {'type': 'call', 'call_id': cid, 'span_id': call_span_id(sid, cid), 'kind': kind,
                                 'name': name[:128], 'start': None, 'end': None, 'status': 'open',
                                 'parent_call_id': None, 'children': []}
        parent = event.get('parent_call_id')
        if node['parent_call_id'] is None and isinstance(parent, str) and parent and parent != cid:
            node['parent_call_id'] = parent
        if phase == 'before' and node['start'] is None:
            node['start'] = ts
        elif phase in END_STATUS:
            node['end'] = ts
            node['status'] = END_STATUS[phase]
            if node['start'] is None:
                node['start'] = ts
    framework = _label(metadata, FRAMEWORK_KEYS)
    return {'id': sid, 'status': body.get('status'), 'trace_id': trace_id, 'source': source,
            'parent_span': parent_span, 'agent': agent or f'session {sid[:8]}', 'framework': framework,
            'calls': calls, 'start': min(starts, default=None)}


def _sort_key(node):
    start = node.get('start')
    return (start is None, start if start is not None else 0.0)


def _creates_cycle(parent_of, child, parent):
    seen = set()
    while parent is not None and parent not in seen:
        if parent == child:
            return True
        seen.add(parent)
        parent = parent_of.get(parent, (None,))[0]
    return False


def build_traces(sessions):
    """Return one dict per trace, in order of first appearance.

    Each trace holds `roots` (session nodes; calls and called sessions nested under `children`),
    the session IDs, agents, frameworks, every stitched handoff, and warnings for headers that
    point at calls nobody recorded.
    """
    infos = {}
    for body in sessions:
        if isinstance(body, dict) and body.get('id') is not None:
            info = _session_info(body)
            infos[info['id']] = info
    by_span = {}
    for info in infos.values():
        for cid, call in info['calls'].items():
            by_span.setdefault(call['span_id'], []).append((info['id'], cid))

    parent_of, warnings = {}, {}
    for sid, info in infos.items():
        span = info['parent_span']
        if span is None:
            continue
        candidates = [c for c in by_span.get(span, ()) if c[0] != sid]
        same = [c for c in candidates if infos[c[0]]['trace_id'] == info['trace_id']]
        # A caller whose own trace ID was derived (e.g. an OTLP import, which keeps span IDs but
        # not the trace ID) still matches by span ID: 64 random bits make a collision negligible.
        loose = [c for c in candidates if infos[c[0]]['source'] == 'session-id']
        match, matched_by = (same, 'trace-id') if same else (loose, 'span-id')
        if len(match) != 1:
            reason = ('is not in any recorded session (the caller may be traced elsewhere)' if not match
                      else 'is recorded in more than one session')
            warnings.setdefault(sid, []).append(f'parent span {span} of session {sid} {reason}')
            continue
        psid, cid = match[0]
        if _creates_cycle(parent_of, sid, psid):
            warnings.setdefault(sid, []).append(f'handoff from session {psid} to {sid} would close a cycle; left out')
            continue
        parent_of[sid] = (psid, cid, matched_by)

    children_of = {}
    for sid, (psid, cid, _) in parent_of.items():
        children_of.setdefault((psid, cid), []).append(sid)

    def call_tree(info):
        calls = info['calls']
        roots = []
        for cid, call in calls.items():
            node = dict(call, children=[])
            calls[cid] = node
        for cid, node in calls.items():
            parent, seen = node['parent_call_id'], {cid}
            while parent in calls and parent not in seen:  # a call inside a parent loop becomes a root
                seen.add(parent)
                parent = calls[parent]['parent_call_id']
            if node['parent_call_id'] in calls and parent != cid:
                calls[node['parent_call_id']]['children'].append(node)
            else:
                roots.append(node)
        return roots

    def session_node(sid, handoffs, members):
        info = infos[sid]
        members.append(sid)
        roots = call_tree(info)
        for cid, node in info['calls'].items():
            for child in children_of.get((sid, cid), ()):
                psid, pcid, matched_by = parent_of[child]
                handoffs.append({'from_session': psid, 'from_call_id': pcid, 'from_name': node['name'],
                                 'to_session': child, 'to_agent': infos[child]['agent'],
                                 'span_id': node['span_id'], 'matched_by': matched_by})
                node['children'].append(session_node(child, handoffs, members))
        for node in info['calls'].values():
            node['children'].sort(key=_sort_key)
            node.pop('parent_call_id', None)
        roots.sort(key=_sort_key)
        return {'type': 'session', 'session_id': sid, 'agent': info['agent'], 'framework': info['framework'],
                'status': info['status'], 'trace_id_source': info['source'], 'start': info['start'],
                'children': roots}

    traces, order = {}, []
    for sid, info in infos.items():
        if sid in parent_of:
            continue
        handoffs, members = [], []
        root = session_node(sid, handoffs, members)
        explicit = next((infos[m]['trace_id'] for m in members if infos[m]['source'] == 'traceparent'), None)
        trace_id = explicit or info['trace_id']
        if trace_id not in traces:
            order.append(trace_id)
            traces[trace_id] = {'trace_id': trace_id, 'roots': [], 'sessions': [], 'handoffs': [], 'warnings': []}
        trace = traces[trace_id]
        trace['roots'].append(root)
        trace['sessions'].extend(members)
        trace['handoffs'].extend(handoffs)
        trace['warnings'].extend(w for m in members for w in warnings.get(m, ()))

    out = []
    for trace_id in order:
        trace = traces[trace_id]
        trace['roots'].sort(key=_sort_key)
        members = [infos[s] for s in trace['sessions']]
        trace['agents'] = sorted({m['agent'] for m in members})
        trace['frameworks'] = sorted({m['framework'] for m in members if m['framework']})
        trace['span_count'] = sum(len(m['calls']) for m in members)
        trace['multi_agent'] = len(trace['sessions']) > 1
        out.append(trace)
    return out


def trace_for_session(sessions, session_id):
    return next((t for t in build_traces(sessions) if session_id in t['sessions']), None)


def find_trace(sessions, trace_id):
    return next((t for t in build_traces(sessions) if t['trace_id'] == trace_id), None)


def _duration(node):
    if node.get('start') is None or node.get('end') is None:
        return ''
    return f' {max(0.0, node["end"] - node["start"]):.2f}s'


def render_text(trace):
    """Plain-text tree (ASCII only, so it prints on any terminal)."""
    lines = [f"trace {trace['trace_id']}: {len(trace['sessions'])} session(s), "
             f"{len(trace['handoffs'])} handoff(s), {trace['span_count']} call(s)"
             + (f"; frameworks: {', '.join(trace['frameworks'])}" if trace['frameworks'] else '')]

    def walk(node, depth):
        pad = '  ' * depth + '+- '
        if node['type'] == 'session':
            framework = f" [{node['framework']}]" if node['framework'] else ''
            lines.append(f"{pad}agent {node['agent']}{framework} session {node['session_id'][:12]} ({node['status']})")
        else:
            lines.append(f"{pad}{node['kind']} {node['name'] or '?'} {node['status']}{_duration(node)}")
        for child in node['children']:
            walk(child, depth + 1)

    for root in trace['roots']:
        walk(root, 0)
    lines.extend(f'warning: {w}' for w in trace['warnings'])
    return '\n'.join(lines)
