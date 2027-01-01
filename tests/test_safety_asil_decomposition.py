"""ASIL decomposition labels (ISO 26262-9 clause 5), such as "ASIL B(D)" and "QM(B)".

A decomposed requirement is developed to the ASIL outside the brackets and
traces to a parent of the ASIL inside them. Before the fix the requirements
baseline (and the manifest) rejected these labels with a ValueError, so a real
Jira or Polarion export that used decomposition could not be loaded at all.

Self-contained (no FastAPI import) so it runs where the server extras are missing.
"""
import pytest

from backend.safety import check_session, classify_path, from_jira, load_baseline, load_manifest, preflight
from backend.safety.manifest import parse_asil

MANIFEST = load_manifest({'components': [
    {'name': 'brake', 'asil': 'B', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']},
    {'name': 'hmi', 'asil': 'QM', 'paths': ['src/hmi']},
]})
BASELINE = {'source': 'jira', 'requirements': [
    {'id': 'SWR-1', 'status': 'Approved', 'asil': 'ASIL B(D)', 'component': 'brake'},
    {'id': 'SWR-2', 'status': 'Approved', 'asil': 'ASIL D', 'component': 'brake'},
    {'id': 'SWR-3', 'status': 'Approved', 'asil': 'QM(B)', 'component': 'hmi'},
]}


@pytest.mark.parametrize('label, expected', [
    ('ASIL B(D)', ('B', 'D')),
    ('QM(B)', ('QM', 'B')),
    ('asil c(d)', ('C', 'D')),
    ('B (ASIL D)', ('B', 'D')),
    ('ASIL D(D)', ('D', 'D')),
    ('A(B)', ('A', 'B')),
    ('ASIL-D', ('D', None)),
    ('asil_b', ('B', None)),
    (' qm ', ('QM', None)),
    ('ASIL', ('QM', None)),
])
def test_parse_asil(label, expected):
    assert parse_asil(label) == expected


@pytest.mark.parametrize('label', ['E', 'ASIL E', 'B(QM)', 'D(B)', 'B(D', 'B(D)(D)', 'B/D', 'ASIL B D'])
def test_parse_asil_rejects_bad_labels(label):
    with pytest.raises(ValueError):
        parse_asil(label)


def test_baseline_loads_decomposed_requirements():
    b = load_baseline(BASELINE)
    assert b.get('SWR-1')['asil'] == 'B' and b.get('SWR-1')['asil_decomposed_from'] == 'D'
    assert b.get('SWR-1')['asil_label'] == 'ASIL B(D)'
    assert b.get('SWR-2')['asil'] == 'D' and b.get('SWR-2')['asil_decomposed_from'] is None
    assert b.get('SWR-3')['asil'] == 'QM' and b.get('SWR-3')['asil_decomposed_from'] == 'B'
    with pytest.raises(ValueError):
        load_baseline([{'id': 'X-1', 'asil': 'D(B)'}])


def test_jira_export_with_decomposition_converts_and_loads():
    search = {'issues': [{'key': 'SWR-9', 'fields': {'summary': 'Clamp', 'status': {'name': 'Approved'},
                                                    'customfield_10100': {'value': 'ASIL C(D)'}}}]}
    item = load_baseline(from_jira(search, asil_field='customfield_10100')).get('SWR-9')
    assert (item['asil'], item['asil_decomposed_from']) == ('C', 'D')


def test_manifest_component_may_carry_a_decomposed_asil():
    manifest = load_manifest({'components': [{'name': 'brake', 'asil': 'ASIL B(D)', 'paths': ['src/brake']}]})
    assert classify_path('src/brake/torque.c', manifest)['asil'] == 'B'
    assert manifest['components'][0]['asil_decomposed_from'] == 'D'


def _events(rid, path='src/brake/torque.c', test_path='tests/brake/test_torque.cpp'):
    src = f'--- a/{path}\n+++ b/{path}\n-    out = req;\n+    out = clamp(req);\n'
    test = f'--- a/{test_path}\n+++ b/{test_path}\n+// @verifies {rid}\n+    EXPECT_EQ(clamp(9), 5);\n'
    steps = [
        ('agent.start', 'agent', {'goal': {'id': 'g1', 'text': f'{rid}: clamp torque'}, 'initiator': 'alice',
                                  'model': 'm', 'harness': 'h'}),
        ('file.edit', 'apply_patch', {'diff': src}),
        ('file.edit', 'apply_patch', {'diff': test}),
        ('verification.result', 'unit_test', {'type': 'unit_test', 'passed': True, 'qualified': True,
                                              'coverage': {'statement': 1, 'branch': 1}}),
        ('verification.result', 'static_analysis', {'type': 'static_analysis', 'passed': True, 'qualified': True}),
        ('review.completed', 'review', {'reviewer': 'bob', 'approved': True}),
    ]
    return [{'seq': i + 1, 'kind': k, 'name': n, 'payload': p} for i, (k, n, p) in enumerate(steps)]


def _check(rid, **kw):
    report = check_session({'id': 't', 'events': _events(rid, **kw)}, MANIFEST, requirements=BASELINE)
    return report, {f['rule'] for f in report['findings']}


def test_decomposed_requirement_is_checked_at_its_development_level():
    report, found = _check('SWR-1')
    assert report['asil'] == 'B'
    assert 'REQ-003' not in found, report['findings']  # B(D) code in an ASIL B component is not under-classified
    assert report['verdict'] == 'pass', report['findings']
    summary = report['requirements'][0]
    assert (summary['asil'], summary['asil_decomposed_from']) == ('B', 'D')


def test_undecomposed_asil_d_requirement_still_flags_asil_b_code():
    report, found = _check('SWR-2')
    assert report['asil'] == 'D' and 'REQ-003' in found


def test_qm_decomposed_requirement_does_not_escalate_qm_code():
    report, found = _check('SWR-3', path='src/hmi/panel.c', test_path='tests/hmi/test_panel.cpp')
    assert report['asil'] == 'QM' and 'REQ-003' not in found, report['findings']


def test_preflight_accepts_a_decomposed_requirement():
    result = preflight('src/brake/torque.c', ['SWR-1'], MANIFEST, load_baseline(BASELINE))
    assert result['allowed'] is True, result
