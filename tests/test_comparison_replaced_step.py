"""compare(): a step replaced by a different step must not be reported as an edit of the baseline step."""
from types import SimpleNamespace

from backend import trace_mcp
from backend.comparison import compare


def ev(seq, kind, name, **payload):
    return {'seq': seq, 'kind': kind, 'name': name, 'payload': payload}


def session(sid, events):
    return SimpleNamespace(id=sid, events=events, metadata={})


BASE = [ev(1, 'llm.call', 'plan'), ev(2, 'tool.call', 'search', q='x'),
        ev(3, 'tool.call', 'fetch', url='a'), ev(4, 'llm.call', 'answer')]
REPLACED = [ev(1, 'llm.call', 'plan'), ev(2, 'tool.call', 'search', q='x'),
            ev(3, 'tool.call', 'delete_file', path='/tmp/x'), ev(4, 'llm.call', 'answer')]
MODIFIED = [ev(1, 'llm.call', 'plan'), ev(2, 'tool.call', 'search', q='x'),
            ev(3, 'tool.call', 'fetch', url='b'), ev(4, 'llm.call', 'answer')]


def test_replaced_step_is_reported_as_replaced_with_both_steps():
    report = compare(session('a', BASE), session('b', REPLACED))
    assert len(report['differences']) == 1
    d = report['first_divergence']
    assert d['type'] == 'replaced'
    assert d['step'] == ['tool.call', 'fetch', 1]
    assert d['candidate_step'] == ['tool.call', 'delete_file', 1]
    assert (d['baseline_seq'], d['candidate_seq']) == (3, 3)


def test_modified_step_is_still_changed_and_distinguishable_from_replaced():
    changed = compare(session('a', BASE), session('b', MODIFIED))['first_divergence']
    replaced = compare(session('a', BASE), session('b', REPLACED))['first_divergence']
    assert changed['type'] == 'changed'
    assert changed['candidate_step'] == changed['step'] == ['tool.call', 'fetch', 1]
    assert (changed['type'], changed['candidate_step']) != (replaced['type'], replaced['candidate_step'])


def test_uneven_replace_block_keeps_every_candidate_step():
    cand = [ev(1, 'llm.call', 'plan'), ev(2, 'tool.call', 'search', q='x'),
            ev(3, 'tool.call', 'read', p=1), ev(4, 'tool.call', 'write', p=2), ev(5, 'llm.call', 'answer')]
    diffs = compare(session('a', BASE), session('b', cand))['differences']
    assert [(d['type'], d['step'], d['candidate_step']) for d in diffs] == [
        ('replaced', ['tool.call', 'fetch', 1], ['tool.call', 'read', 1]),
        ('added', ['tool.call', 'write', 1], ['tool.call', 'write', 1]),
    ]


def test_missing_step_has_no_candidate_step():
    diffs = compare(session('a', BASE), session('b', BASE[:3]))['differences']
    assert [(d['type'], d['candidate_step']) for d in diffs] == [('missing', None)]


def test_trace_mcp_summary_names_the_candidate_step():
    bodies = {'a': {'id': 'a', 'events': BASE}, 'b': {'id': 'b', 'events': REPLACED}}
    reader = SimpleNamespace(get=lambda sid: bodies[sid])
    out = trace_mcp.compare_sessions(reader, {'baseline': 'a', 'candidate': 'b'})
    assert 'replaced' in out['summary'] and 'delete_file' in out['summary']
    assert out['differences'][0]['candidate_step'] == ['tool.call', 'delete_file', 1]
