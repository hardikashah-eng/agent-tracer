import copy
import json

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.safety import check_session, classify_path, load_manifest, parse_diff, to_markdown, trace_digest
from backend.safety.__main__ import main as cli
from backend.tracer import tracer

MANIFEST = load_manifest({'components': [
    {'name': 'brake', 'asil': 'B', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']},
    {'name': 'steer', 'asil': 'D', 'paths': ['src/steer/*'], 'test_paths': ['tests/steer/*']},
]})


class Trace:
    def __init__(self, goal='SWR-1: fix clamp', initiator='alice', model='m', harness='h', **extra):
        self.events = []
        self.emit('agent.start', 'agent', {'goal': {'id': 'g1', 'text': goal}, 'initiator': initiator,
                                           'model': model, 'harness': harness, **extra})

    def emit(self, kind, name, payload=None, call_id=None):
        self.events.append({'seq': len(self.events) + 1, 'kind': kind, 'name': name, 'call_id': call_id,
                            'payload': payload or {}})
        return self

    def tool(self, name, arguments, result='ok', after_kind='tool.after'):
        cid = f'c{len(self.events) + 1}'
        self.emit('tool.before', name, {'arguments': arguments}, cid)
        return self.emit(after_kind, name, {'result': result} if after_kind == 'tool.after' else {'error': result}, cid)

    def edit(self, diff, **extra):
        return self.emit('file.edit', 'apply_patch', {'diff': diff, **extra})

    def verify(self, vtype, passed=True, **extra):
        payload = {'type': vtype, 'passed': passed, 'tool': vtype, 'qualified': True, **extra}
        return self.emit('verification.result', vtype, payload)

    def review(self, reviewer='bob', approved=True):
        return self.emit('review.completed', 'review', {'reviewer': reviewer, 'approved': approved})

    def check(self, strict=False, manifest=MANIFEST):
        return check_session({'id': 't', 'events': self.events}, manifest, strict=strict)


SRC = '--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n-    out = req;\n+    out = clamp(req);\n'
TEST = '--- a/tests/brake/test_torque.cpp\n+++ b/tests/brake/test_torque.cpp\n+    EXPECT_EQ(clamp(9), 5);\n'


def clean():
    return (Trace().edit(SRC).edit(TEST).verify('unit_test', coverage={'statement': 100, 'branch': 1.0})
            .verify('static_analysis').review())


def rules(report, severity=None):
    return {f['rule'] for f in report['findings'] if severity is None or f['severity'] == severity}


def test_manifest_classification_and_validation():
    assert classify_path('./src/brake/a/b.c', MANIFEST) == {'path': 'src/brake/a/b.c', 'component': 'brake', 'asil': 'B', 'is_test': False}
    assert classify_path('/tests/brake/test_x.cpp', MANIFEST)['is_test'] is True
    other = classify_path('tools/test_helper.py', MANIFEST)
    assert other['asil'] == 'QM' and other['is_test'] is True and other['component'] is None
    assert classify_path('src/attest_util.c', MANIFEST)['is_test'] is False
    with pytest.raises(ValueError):
        load_manifest({'components': [{'name': 'x', 'asil': 'E', 'paths': ['x/*']}]})
    with pytest.raises(ValueError):
        load_manifest({'components': [{'name': 'x', 'asil': 'B'}]})


def test_parse_diff_formats():
    assert parse_diff(SRC) == {'src/brake/torque.c': (['    out = clamp(req);'], ['    out = req;'])}
    patch = '*** Update File: src/a.c\n-old\n+new\n*** Add File: src/b.c\n+x\n'
    assert parse_diff(patch) == {'src/a.c': (['new'], ['old']), 'src/b.c': (['x'], [])}


def test_clean_session_passes_and_supports_td1():
    t = clean()
    original = copy.deepcopy(t.events)
    report = t.check()
    assert report['verdict'] == 'pass' and report['findings'] == []
    assert report['asil'] == 'B' and report['components'] == ['brake'] and report['requirement_ids'] == ['SWR-1']
    assert report['tool_confidence']['tool_error_detection'].startswith('TD1 supported')
    assert t.events == original
    assert 'PASS (ASIL B)' in to_markdown(report)


def test_tampering_detected_from_inferred_tool_calls():
    t = Trace()
    t.tool('edit_file', {'path': 'src/brake/ramp.c', 'old_string': 'r = a;', 'new_string': 'r = a / 2; // NOLINT'})
    t.tool('bash', {'command': 'ctest -R ramp'}, {'exit_code': 1})
    t.tool('str_replace', {'path': 'tests/brake/test_ramp.cpp', 'old_string': 'EXPECT_EQ(r, 4);\nASSERT_TRUE(ok);',
                           'new_string': 'EXPECT_EQ(r, 2);'})
    t.tool('bash', {'command': 'ctest -R ramp'}, {'exit_code': 0})
    report = t.check()
    assert report['verdict'] == 'fail'
    assert {'TAMPER-001', 'TAMPER-002', 'TAMPER-003'} <= rules(report, 'blocker')
    assert [e['source'] for e in report['edits']] == ['inferred', 'inferred']
    assert any('inferred from shell' in r for r in report['tool_confidence']['reasons'])


def test_verification_missing_stale_failing_and_coverage():
    stale = Trace().edit(SRC).verify('unit_test', coverage={'statement': 1, 'branch': 1}).verify('static_analysis').edit(TEST).review()
    report = stale.check()
    assert [f['title'] for f in report['findings'] if f['rule'] == 'VERIF-001'] == ['Unit test is stale', 'Static analysis is stale']
    failing = Trace().edit(SRC).verify('unit_test', False, coverage={'statement': 1, 'branch': 1}).verify('static_analysis').review()
    assert any(f['title'] == 'Unit test failing' for f in failing.check()['findings'])
    low = Trace().edit(SRC).verify('unit_test', coverage={'statement': 0.92}).verify('static_analysis').review()
    titles = {f['title'] for f in low.check()['findings'] if f['rule'] == 'VERIF-002'}
    assert titles == {'statement coverage below target', 'branch coverage not reported'}


def test_code_and_test_change_after_failure_is_warning_and_rerun_flagged():
    t = Trace().edit(SRC).verify('unit_test', False).edit(SRC).edit(TEST)
    t.verify('unit_test', coverage={'statement': 1, 'branch': 1}).verify('static_analysis').review()
    report = t.check()
    assert 'TAMPER-001' in rules(report, 'warning') and report['verdict'] == 'pass'
    assert report['tool_confidence']['tool_error_detection'] == 'TD1 not established'
    flaky = Trace().edit(SRC).verify('unit_test', False, command='ctest').verify('unit_test', command='ctest')
    assert 'TAMPER-004' in rules(flaky.check(), 'warning')


def test_failure_streak_yields_one_tamper_finding():
    t = Trace().edit(SRC).verify('unit_test', False).edit(TEST).verify('unit_test', False).edit(TEST).verify('unit_test')
    assert sum(f['rule'] == 'TAMPER-001' for f in t.check()['findings']) == 1


def test_disabled_test_and_overwrite():
    t = Trace().edit('*** Update File: tests/brake/test_a.cpp\n+TEST(A, DISABLED_Clamp) {}\n')
    assert 'TAMPER-003' in rules(t.check(), 'blocker')
    t = Trace().tool('write_file', {'path': 'tests/brake/test_a.cpp', 'content': 'TEST(A, B) {}'})
    assert 'TAMPER-003' in rules(t.check(), 'info')


@pytest.mark.parametrize('reviews, severity, title', [
    ([], 'pending', 'Independent review pending'),
    ([('alice', True)], 'blocker', 'Review is not independent'),
    ([('bob', False)], 'blocker', 'Review rejected the change'),
])
def test_review_outcomes(reviews, severity, title):
    t = Trace().edit(SRC).verify('unit_test', coverage={'statement': 1, 'branch': 1}).verify('static_analysis')
    for reviewer, approved in reviews:
        t.review(reviewer, approved)
    found = [f for f in t.check()['findings'] if f['rule'] == 'REVIEW-001']
    assert [(f['severity'], f['title']) for f in found] == [(severity, title)]
    assert t.check()['verdict'] == ('pending_review' if severity == 'pending' else 'fail')


def test_stale_review_and_asil_d_mcdc():
    t = Trace().edit('*** Update File: src/steer/a.c\n+x\n').review().edit('*** Update File: src/steer/a.c\n+y\n')
    t.verify('unit_test', coverage={'statement': 1, 'branch': 1}).verify('static_analysis')
    report = t.check()
    assert report['asil'] == 'D'
    titles = {f['title'] for f in report['findings']}
    assert {'Review is stale', 'mcdc coverage not reported'} <= titles


def test_qm_untraced_is_warning_and_strict_fails():
    t = Trace(goal='Speed up build', harness=None).tool('write_file', {'path': 'scripts/build.sh', 'content': 'ninja'})
    report = t.check()
    assert report['asil'] == 'QM' and report['verdict'] == 'pass'
    assert {'TRACE-001', 'CONFIG-001'} <= rules(report, 'warning')
    assert t.check(strict=True)['verdict'] == 'fail'


def test_scope_and_untraced_blocker_for_asil_code():
    t = Trace(goal='Fix clamp', scope=['src/brake/torque.c']).edit(SRC)
    t.edit('*** Update File: src/brake/other.c\n+y\n')
    report = t.check()
    assert {'TRACE-001', 'TRACE-002'} <= rules(report, 'blocker')
    assert next(f for f in report['findings'] if f['rule'] == 'TRACE-002')['paths'] == ['src/brake/other.c']


def test_no_edits_failed_edits_and_no_double_counting():
    assert Trace().check()['verdict'] == 'no_code_changes'
    failed = Trace().tool('edit_file', {'path': 'src/brake/a.c', 'old_string': 'a', 'new_string': 'b'}, 'denied', 'tool.error')
    assert failed.check()['verdict'] == 'no_code_changes'
    t = Trace().edit(SRC).tool('edit_file', {'path': 'src/brake/torque.c', 'old_string': 'a', 'new_string': 'b'})
    t.tool('bash', {'command': 'ctest'}, {'exit_code': 1}).verify('unit_test')
    report = t.check()
    assert len(report['edits']) == 1 and [v['source'] for v in report['verifications']] == ['explicit']


def test_trace_digest_is_deterministic_and_tamper_evident():
    t = clean()
    assert trace_digest(t.events) == trace_digest(copy.deepcopy(t.events))
    changed = copy.deepcopy(t.events)
    changed[-1]['payload']['approved'] = False
    assert trace_digest(changed) != trace_digest(t.events)
    assert clean().check()['evidence']['report_digest'] == clean().check()['evidence']['report_digest']


def test_cli_exit_codes(tmp_path, capsys):
    manifest = tmp_path / 'm.json'
    manifest.write_text(json.dumps({'components': [{'name': 'brake', 'asil': 'B', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']}]}))
    good, pending, bad = tmp_path / 'good.json', tmp_path / 'pending.json', tmp_path / 'bad.json'
    good.write_text(json.dumps({'id': 'good', 'events': clean().events}))
    pend = Trace().edit(SRC).verify('unit_test', coverage={'statement': 1, 'branch': 1}).verify('static_analysis')
    pending.write_text(json.dumps({'id': 'pending', 'events': pend.events}))
    bad.write_text(json.dumps({'id': 'bad', 'events': Trace(goal='no id').edit(SRC).events}))
    assert cli([str(good), '--manifest', str(manifest)]) == 0
    assert cli([str(pending), '--manifest', str(manifest)]) == 0
    assert cli([str(pending), '--manifest', str(manifest), '--require-review']) == 1
    out = tmp_path / 'r.json'
    assert cli([str(good), str(bad), '--manifest', str(manifest), '--format', 'json', '-o', str(out)]) == 1
    assert json.loads(out.read_text())['summary'] == {'pass': 1, 'pending_review': 0, 'fail': 1, 'no_code_changes': 0}
    assert cli([str(good), '--manifest', str(tmp_path / 'missing.json')]) == 2
    assert cli([str(good), '--session', 'nope']) == 2
    capsys.readouterr()


def test_safety_api(monkeypatch, tmp_path):
    manifest = tmp_path / 'm.json'
    manifest.write_text(json.dumps({'components': [{'name': 'brake', 'asil': 'B', 'paths': ['src/brake']}]}))
    monkeypatch.setenv('AGENT_TRACER_SAFETY_MANIFEST', str(manifest))
    s = tracer.create()
    try:
        for e in Trace().edit(SRC).events:
            tracer.emit(s, e['kind'], e['name'], e['payload'])
        original = copy.deepcopy(s.events)
        with TestClient(app) as client:
            body = client.get(f'/api/sessions/{s.id}/safety').json()
            assert body['asil'] == 'B' and body['verdict'] == 'fail'
            assert client.get('/api/sessions/missing/safety').status_code == 404
        assert s.events == original
    finally:
        tracer.sessions.pop(s.id)
