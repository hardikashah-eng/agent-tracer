from fastapi.testclient import TestClient

from backend.main import app, tracer
from backend.tracer import Tracer
from backend.comparison import compare


def run(t, order, changed=None):
    s = t.create()
    parents = {branch: t.emit(s, 'llm.before', 'model', {'step_id': branch})['call_id']
               for branch in order}
    starts = {b: t.emit(s, 'tool.before', 'lookup', {'step_id': 'lookup', 'parent_call_id': parents[b]})
              for b in order}
    for b in reversed(order):
        t.emit(s, 'tool.after', 'lookup', {'step_id': 'lookup', 'parent_call_id': parents[b],
                                          'call_id': starts[b]['call_id'], 'result': changed if b == 'a' and changed else b})
    return s


def test_semantic_alignment_removes_false_divergence_and_keeps_real_change():
    a = run(tracer, ('a', 'b'))
    b = run(tracer, ('b', 'a'))
    c = run(tracer, ('b', 'a'), changed='changed')
    try:
        client = TestClient(app)
        check = lambda s: client.get('/api/compare', params={'baseline': a.id, 'candidate': s.id}).json()
        assert not check(b)['differences']
        report = check(c)
        assert len(report['differences']) == 1
        difference = report['first_divergence']
        assert difference['type'] == 'changed'
        assert difference['baseline']['payload']['result'] == 'a'
        assert difference['candidate']['payload']['result'] == 'changed'
    finally:
        for s in (a, b, c):
            tracer.sessions.pop(s.id)


def test_parent_move_is_structural_change_and_renamed_tools_are_visible():
    t = Tracer()
    a = run(t, ('a', 'b'))
    b = run(t, ('a', 'b'))
    candidate_after = next(e for e in b.events if e['kind'] == 'tool.after')
    candidate_after['name'] = 'different-tool'
    assert compare(a, b)['first_divergence']['type'] == 'changed'
    candidate_after['name'] = 'lookup'
    before = next(e for e in b.events if e['call_id'] == candidate_after['call_id'])
    before['parent_call_id'] = b.events[0]['call_id']
    before['payload']['parent_call_id'] = b.events[0]['call_id']
    assert compare(a, b)['differences']


def siblings(t, order, *, same_input=False, changes=None):
    s = t.create()
    parent = t.emit(s, 'llm.before', 'plan', {'step_id': 'plan'})['call_id']
    starts = {key: t.emit(s, 'tool.before', 'lookup', {
        'step_id': 'lookup', 'parent_call_id': parent,
        'arguments': {'key': 'same' if same_input else key},
    })['call_id'] for key in order}
    for key in reversed(order):
        t.emit(s, 'tool.after', 'lookup', {
            'step_id': 'lookup', 'parent_call_id': parent, 'call_id': starts[key],
            'result': (changes or {}).get(key, key),
        })
    return s


def test_same_step_siblings_match_by_content_not_start_order():
    t = Tracer()
    for same_input in (False, True):
        a = siblings(t, ('a', 'b'), same_input=same_input)
        b = siblings(t, ('b', 'a'), same_input=same_input)
        assert not compare(a, b)['differences']
        c = siblings(t, ('b', 'a'), same_input=same_input, changes={'a': 'changed'})
        differences = compare(a, c)['differences']
        assert len(differences) == 1
        assert differences[0]['type'] == 'changed'
        assert differences[0]['baseline']['payload']['result'] == 'a'
        assert differences[0]['candidate']['payload']['result'] == 'changed'


def test_same_step_siblings_keep_missing_and_added_visible():
    t = Tracer()
    a = siblings(t, ('a', 'b'))
    b = siblings(t, ('b',))
    c = siblings(t, ('c', 'b', 'a'))
    for candidate, kind in ((b, 'missing'), (c, 'added')):
        differences = compare(a, candidate)['differences']
        assert len(differences) == 2
        assert {diff['type'] for diff in differences} == {kind}
