"""Cache-prefix stability must see a system prompt that changes after its first 200 characters."""
import hashlib

from backend.advisor import analyze_sessions
from backend.advisor.decompose import _snapshot_composition

BASE = 'You are a PR review agent. Review open pull requests and summarise risks. ' * 4  # ~300 chars


def _session(tails, *, with_hash=False):
    events, seq, ts = [], 0, 1000.0

    def ev(kind, name, payload, call_id=None, dt=0.0):
        nonlocal seq, ts
        seq += 1
        ts += dt
        events.append({'seq': seq, 'ts': ts, 'kind': kind, 'name': name, 'call_id': call_id, 'payload': payload})

    for i, tail in enumerate(tails):
        text = BASE + tail
        msg = {'id': 'sys', 'role': 'system', 'content': text, 'estimated_tokens': 80}
        if with_hash:
            msg['content_hash'] = hashlib.sha256(text.encode('utf-8')).hexdigest()
        ev('context.snapshot', 'prompt', {'messages': [msg, {'id': 'u', 'role': 'user', 'content': 'go', 'estimated_tokens': 20}]})
        ev('llm.before', 'model', {}, f'l{i}')
        ev('llm.after', 'model', {'output': 'ok', 'usage': {'input_tokens': 1000, 'output_tokens': 50,
                                                           'cache_read_input_tokens': 10}}, f'l{i}', 1.0)
    return {'id': 's1', 'events': events}


def _prefix_finding(report):
    found = [r for r in report['recommendations'] if r['detector'] == 'cache_prefix_unstable']
    return found[0] if found else None


def test_volatile_tail_after_200_chars_counts_as_prefix_change():
    assert len(BASE) > 200
    report = analyze_sessions([_session([f'Current time: 10:0{i}' for i in range(5)])])
    turns = report['sessions'][0]['token_budget']['turns']
    assert len({t['prefix_hash'] for t in turns}) == 5
    finding = _prefix_finding(report)
    assert finding is not None
    assert 'prefix changed 4 times' in finding['evidence'][0]['detail']


def test_stable_long_prompt_is_not_flagged():
    report = analyze_sessions([_session(['Current time: fixed'] * 5)])
    turns = report['sessions'][0]['token_budget']['turns']
    assert len({t['prefix_hash'] for t in turns}) == 1
    assert _prefix_finding(report) is None


def test_computed_hash_matches_snapshot_context_content_hash():
    text_tail = 'Current time: 10:00'
    raw = _snapshot_composition(_session([text_tail])['events'][0], {})[3]
    hashed = _snapshot_composition(_session([text_tail], with_hash=True)['events'][0], {})[3]
    assert raw == hashed


def test_prefix_hash_does_not_carry_prompt_text():
    prefix = _snapshot_composition(_session(['tail'])['events'][0], {})[3]
    assert 'PR review agent' not in prefix


def test_non_string_content_is_hashed_whole():
    blocks = [{'type': 'text', 'text': 'x' * 300 + str(i)} for i in range(2)]
    a = {'payload': {'messages': [{'id': 's', 'role': 'system', 'content': [blocks[0]]}]}}
    b = {'payload': {'messages': [{'id': 's', 'role': 'system', 'content': [blocks[1]]}]}}
    assert _snapshot_composition(a, {})[3] != _snapshot_composition(b, {})[3]
