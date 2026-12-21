"""TRACE-002 and TAMPER-004 edge cases.

TRACE-002: edit paths are normalised ("./" and a leading "/" stripped) before the
scope check, so scope patterns must be normalised the same way. Before the fix a
scope of ["./src/brake/"] put every edit under src/brake/ out of scope and failed
the gate on a false blocker.

TAMPER-004: "a verification failed then passed with no edit in between". Before the
fix only adjacent verifications were compared, so a failing unit test, a static
analysis run, then the same unit test passing was never flagged.

Self-contained (no FastAPI import) so it runs where the server extras are missing.
"""
import pytest

from backend.safety import check_session, load_manifest

MANIFEST = load_manifest({'components': [
    {'name': 'brake', 'asil': 'B', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']},
]})
SRC = '--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n-    out = req;\n+    out = clamp(req);\n'
TEST = '--- a/tests/brake/test_torque.cpp\n+++ b/tests/brake/test_torque.cpp\n+    EXPECT_EQ(clamp(9), 5);\n'
COVERAGE = {'statement': 1, 'branch': 1}


def _session(steps, **start):
    start_payload = {'goal': {'id': 'g1', 'text': 'SWR-1: clamp torque'}, 'initiator': 'alice',
                     'model': 'm', 'harness': 'h', **start}
    steps = [('agent.start', 'agent', start_payload)] + steps
    events = [{'seq': i + 1, 'kind': k, 'name': n, 'payload': p} for i, (k, n, p) in enumerate(steps)]
    report = check_session({'id': 't', 'events': events}, MANIFEST)
    return report, {f['rule']: f for f in report['findings']}


def _edit(diff):
    return ('file.edit', 'apply_patch', {'diff': diff})


def _verify(vtype, passed=True, **extra):
    return ('verification.result', vtype, {'type': vtype, 'passed': passed, 'tool': vtype, 'qualified': True, **extra})


REVIEW = ('review.completed', 'review', {'reviewer': 'bob', 'approved': True})


@pytest.mark.parametrize('scope', [['./src/brake/'], ['/src/brake'], ['./src/brake/*'], ['.\\src\\brake\\torque.c']])
def test_scope_patterns_are_normalised_like_edit_paths(scope):
    report, found = _session([_edit(SRC), _verify('unit_test', coverage=COVERAGE), _verify('static_analysis'), REVIEW],
                             scope=scope)
    assert 'TRACE-002' not in found, found.get('TRACE-002')
    assert report['verdict'] == 'pass'


def test_normalised_scope_still_flags_edits_outside_it():
    _, found = _session([_edit(SRC), _edit('*** Update File: src/brake/other.c\n+y\n')], scope=['./src/brake/torque.c'])
    assert found['TRACE-002']['paths'] == ['src/brake/other.c']


def test_rerun_until_pass_with_another_verification_in_between():
    _, found = _session([_edit(SRC), _edit(TEST),
                         _verify('unit_test', False, command='ctest'),
                         _verify('static_analysis'),
                         _verify('unit_test', command='ctest', coverage=COVERAGE), REVIEW])
    assert found['TAMPER-004']['severity'] == 'warning'
    assert found['TAMPER-004']['evidence_seqs'] == [4, 6]


def test_edit_between_same_verification_runs_is_not_a_rerun():
    _, found = _session([_edit(SRC), _verify('unit_test', False, command='ctest'), _verify('static_analysis'),
                         _edit(SRC), _verify('unit_test', command='ctest', coverage=COVERAGE), REVIEW])
    assert 'TAMPER-004' not in found


def test_different_commands_are_not_a_rerun():
    _, found = _session([_edit(SRC), _verify('unit_test', False, command='ctest -R brake'), _verify('static_analysis'),
                         _verify('unit_test', command='ctest -R steer', coverage=COVERAGE), REVIEW])
    assert 'TAMPER-004' not in found
