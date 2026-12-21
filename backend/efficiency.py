"""Context efficiency diagnostics. Estimates are explicitly heuristic, not provider billing."""
import json
from collections import defaultdict


def _words(text):
    import re
    return set(re.findall(r'[a-zA-Z0-9_]{4,}', text.lower()))


def _content_key(m):
    """Hashable stand-in for a message's content (snapshots store text, but ingested events may not)."""
    c = m.get('content')
    return c if isinstance(c, str) or c is None else json.dumps(c, sort_keys=True, default=str)


def _align(prev, current):
    """Pair each message of `current` with the message of `prev` it continues.

    Ids alone are not a stable identity: snapshot_context's default id is
    `{role}-{position}`, so when the start of a prompt is dropped (sliding window,
    truncation, compaction) a kept message takes an id that an older, different
    message had. Pair in three passes so a shifted message is not read as an edit:
    same id and same content, then same content under another id (moved), then
    same id with other content (modified). Returns ({current index: (prev index,
    how)}, set of unpaired prev indices).
    """
    pairs, free_prev = {}, set(range(len(prev)))

    def run(how, key):
        by_key = defaultdict(list)
        for j in sorted(free_prev):
            by_key[key(prev[j])].append(j)
        for i, m in enumerate(current):
            if i in pairs:
                continue
            bucket = by_key.get(key(m))
            if bucket:
                j = bucket.pop(0)
                free_prev.discard(j)
                pairs[i] = (j, how)

    run('same', lambda m: (str(m['id']), _content_key(m)))
    run('moved', _content_key)
    run('modified', lambda m: str(m['id']))
    return pairs, free_prev


def analyze(events, *, large_tool_tokens=100, duplicate_similarity=0.85):
    snapshots = [e for e in events if e['kind'] == 'context.snapshot']
    findings = []
    calls = []
    seen = {}
    source_first_seen = {}
    all_used_ids = set()
    for index, event in enumerate(snapshots):
        p = event['payload']
        messages = p.get('messages', [])
        current_ids = {str(m['id']) for m in messages}
        all_used_ids.update(current_ids)
        by_category = defaultdict(int)
        prev = snapshots[index - 1]['payload'].get('messages', []) if index else []
        prev_ids = {str(m['id']) for m in prev}
        pairs, removed = _align(prev, messages)
        for i, m in enumerate(messages):
            by_category[m.get('category', 'unknown')] += m.get('estimated_tokens', 0)
            mid = str(m['id'])
            how = pairs.get(i, (None, None))[1]
            # An unpaired message whose id was absent from the previous prompt may be an
            # older message coming back; compare it with what that id last held.
            reappeared_changed = how is None and mid not in prev_ids and mid in seen and seen[mid] != m.get('content')
            if how == 'modified' or reappeared_changed:
                findings.append({'severity': 'info', 'kind': 'message_modified', 'snapshot_seq': event['seq'], 'message_id': mid, 'detail': 'Existing message changed between snapshots.'})
            seen[mid] = m.get('content')
            if m.get('category') == 'tool':
                source_first_seen.setdefault(mid, event['seq'])
                size = m.get('estimated_tokens', 0)
                if size >= large_tool_tokens and how is None:
                    findings.append({'severity': 'warning', 'kind': 'large_tool_output', 'snapshot_seq': event['seq'], 'message_id': mid, 'estimated_tokens': size, 'detail': f'Tool output adds approximately {size} tokens; consider selective extraction.'})
        for j in sorted(removed):
            findings.append({'severity': 'warning', 'kind': 'context_removed', 'snapshot_seq': event['seq'], 'message_id': str(prev[j]['id']), 'detail': 'Message disappeared from the outbound prompt; could be truncation, compaction, or intentional omission.'})
        unique = []
        for m in messages:
            tokens = _words(str(m.get('content', '')))
            if len(tokens) < 8:
                continue
            for prior in unique:
                prev_tokens = prior[1]
                similarity = len(tokens & prev_tokens) / max(1, len(tokens | prev_tokens))
                if similarity >= duplicate_similarity:
                    findings.append({'severity': 'info', 'kind': 'duplicate_content', 'snapshot_seq': event['seq'], 'message_id': str(m['id']), 'related_id': str(prior[0]['id']), 'similarity': round(similarity, 2), 'detail': 'Two messages contain highly overlapping text within this prompt.'})
                    break
            unique.append((m, tokens))
        calls.append({'seq': event['seq'], 'name': event['name'], 'estimated_tokens': p.get('estimated_tokens', 0), 'categories': dict(by_category), 'message_count': len(messages)})
    # Tool responses not present in any observed outbound prompt. Only report if a subsequent snapshot exists.
    for event in events:
        if event['kind'] != 'tool.after':
            continue
        subsequent = [s for s in snapshots if s['seq'] > event['seq']]
        if not subsequent:
            continue
        matching = [m for s in subsequent for m in s['payload'].get('messages', []) if m.get('category') == 'tool' and m.get('source') == event['name']]
        if not matching:
            findings.append({'severity': 'warning', 'kind': 'unused_tool_result', 'snapshot_seq': subsequent[0]['seq'], 'source_event_seq': event['seq'], 'detail': f'Tool result from {event["name"]} was not attributed to a subsequent model prompt. Check provenance instrumentation.'})
    totals = [c['estimated_tokens'] for c in calls]
    return {'snapshots': len(calls), 'calls': calls, 'findings': findings,
            'summary': {'latest_prompt_estimated_tokens': totals[-1] if totals else 0,
                        'peak_prompt_estimated_tokens': max(totals, default=0),
                        'cumulative_prompt_estimated_tokens': sum(totals),
                        'potential_repeated_prompt_tokens': sum(totals[:-1]),
                        'warning_count': sum(f['severity'] == 'warning' for f in findings)},
            'disclaimer': 'Token counts are estimated from captured message text (not provider usage). Repeated prompt tokens are not necessarily waste. Removed messages do not prove truncation; unused results depend on source attribution.'}
