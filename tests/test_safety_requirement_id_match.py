"""REQ-005 and REQ-006 must match whole requirement IDs, not substrings.

A test that cites SWR-14 does not verify SWR-1, and an @implements tag for
SWR-12 does not trace a change to SWR-1. Before the fix both counted, so an
ASIL B change could pass the gate with no test linked to its requirement.

Self-contained (no FastAPI import) so it runs where the server extras are missing.
"""
import pytest

from backend.safety import check_session, load_manifest

MANIFEST = load_manifest({'components': [
    {'name': 'brake', 'asil': 'B', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']},
]})
BASELINE = {'source': 'jira', 'requirements': [
    {'id': 'SWR-1', 'status': 'Approved', 'asil': 'B', 'component': 'brake'},
    {'id': 'SWR-12', 'status': 'Approved', 'asil': 'B', 'component': 'brake'},
    {'id': 'SWR-14', 'status': 'Approved', 'asil': 'B', 'component': 'brake'},
]}


def _events(test_line, src_extra=''):
    src = '--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n-    out = req;\n+    out = clamp(req);\n' + src_extra
    test = ('--- a/tests/brake/test_torque.cpp\n+++ b/tests/brake/test_torque.cpp\n'
            f'+{test_line}\n+    EXPECT_EQ(clamp(9), 5);\n')
    steps = [
        ('agent.start', 'agent', {'goal': {'id': 'g1', 'text': 'SWR-1: clamp torque'}, 'initiator': 'alice',
                                  'model': 'm', 'harness': 'h'}),
        ('file.edit', 'apply_patch', {'diff': src}),
        ('file.edit', 'apply_patch', {'diff': test}),
        ('verification.result', 'unit_test', {'type': 'unit_test', 'passed': True, 'qualified': True,
                                              'coverage': {'statement': 1, 'branch': 1}}),
        ('verification.result', 'static_analysis', {'type': 'static_analysis', 'passed': True, 'qualified': True}),
        ('review.completed', 'review', {'reviewer': 'bob', 'approved': True}),
    ]
    return [{'seq': i + 1, 'kind': k, 'name': n, 'payload': p} for i, (k, n, p) in enumerate(steps)]


def _rules(events, manifest=MANIFEST):
    report = check_session({'id': 't', 'events': events}, manifest, requirements=BASELINE)
    return report, {f['rule'] for f in report['findings']}


@pytest.mark.parametrize('line', ['// @verifies SWR-14', '// @verifies SWR-12', '// covers SWR-1a', '// XSWR-1'])
def test_longer_or_embedded_id_does_not_link_test(line):
    report, found = _rules(_events(line))
    assert 'REQ-005' in found
    assert report['verdict'] == 'fail'
    req5 = next(f for f in report['findings'] if f['rule'] == 'REQ-005')
    assert req5['title'] == 'No passing test linked to SWR-1'


@pytest.mark.parametrize('line', ['// @verifies SWR-1', '// @verifies SWR-1, SWR-14', 'TEST(Brake, SWR_x) { // SWR-1',
                                  '// [SWR-1]', '// SWR-1.'])
def test_exact_id_links_test(line):
    report, found = _rules(_events(line))
    assert 'REQ-005' not in found, report['findings']
    assert report['verdict'] == 'pass'


def test_implements_tag_needs_the_exact_id():
    manifest = load_manifest({'components': [{'name': 'brake', 'asil': 'B', 'paths': ['src/brake'],
                                              'test_paths': ['tests/brake/*']}],
                              'asil_requirements': {'B': {'implements_tag': True}}})
    _, wrong = _rules(_events('// @verifies SWR-1', '+    /* @implements SWR-12 */\n'), manifest)
    assert 'REQ-006' in wrong
    _, right = _rules(_events('// @verifies SWR-1', '+    /* @implements SWR-1 */\n'), manifest)
    assert 'REQ-006' not in right
