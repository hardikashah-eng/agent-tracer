import json

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.safety import check_session, from_jira, load_baseline, load_manifest, preflight
from backend.safety.__main__ import main as cli
from backend.safety.hook import run as run_hook
from backend.safety.requirements import main as convert
from tests.test_safety import MANIFEST, SRC, Trace

BASELINE = {'source': 'jira', 'exported_at': '2026-11-27', 'requirements': [
    {'id': 'SWR-1', 'status': 'Approved', 'asil': 'B', 'component': 'brake'},
    {'id': 'SWR-2', 'status': 'Draft', 'asil': 'B', 'component': 'brake'},
    {'id': 'SWR-3', 'status': 'Approved', 'asil': 'ASIL-D', 'components': ['steer']},
    {'id': 'SWR-4', 'status': 'Approved', 'asil': 'B', 'component': 'brake', 'verified_by': ['tests/brake/test_t.cpp']},
]}
TEST_LINKED = '--- a/tests/brake/test_t.cpp\n+++ b/tests/brake/test_t.cpp\n+// @verifies SWR-1\n+    EXPECT_EQ(clamp(9), 5);\n'


def full(goal='SWR-1: clamp', src=SRC, test=TEST_LINKED, **verify):
    return (Trace(goal=goal).edit(src).edit(test)
            .verify('unit_test', coverage={'statement': 1, 'branch': 1, 'mcdc': 1}, **verify)
            .verify('static_analysis').review())


def check(trace, baseline=BASELINE):
    return check_session({'id': 't', 'events': trace.events}, MANIFEST, requirements=baseline)


def rules(report, severity=None):
    return {f['rule'] for f in report['findings'] if severity is None or f['severity'] == severity}


def test_baseline_parsing_and_validation():
    b = load_baseline(BASELINE)
    assert b.get('SWR-3')['asil'] == 'D' and b.get('SWR-3')['components'] == ['steer']
    assert b.is_approved(b.get('SWR-1')) and not b.is_approved(b.get('SWR-2'))
    assert load_baseline([{'id': 'X-1', 'asil': 'qm'}]).get('X-1')['asil'] == 'QM'
    with pytest.raises(ValueError):
        load_baseline({'requirements': [{'id': 'X', 'asil': 'E'}]})
    with pytest.raises(ValueError):
        load_baseline({'requirements': [{'title': 'no id'}]})
    custom = load_baseline(BASELINE, ['draft'])
    assert custom.is_approved(custom.get('SWR-2'))


def test_linked_approved_requirement_passes_with_digest():
    report = check(full())
    assert report['verdict'] == 'pass', report['findings']
    assert report['requirements'] == [{'id': 'SWR-1', 'known': True, 'status': 'Approved', 'approved': True, 'asil': 'B',
                                       'asil_decomposed_from': None, 'components': ['brake'], 'title': None}]
    assert report['evidence']['requirements_digest'] == load_baseline(BASELINE).digest
    assert 'SWR-1 (Approved, ASIL B)' in __import__('backend.safety', fromlist=['to_markdown']).to_markdown(report)


def test_without_baseline_req_rules_do_not_run():
    report = check(full(test='--- a/tests/brake/test_t.cpp\n+++ b/tests/brake/test_t.cpp\n+EXPECT_EQ(1, 1);\n'), None)
    assert not any(f['rule'].startswith('REQ') for f in report['findings'])
    assert report['requirements'] is None and report['evidence']['requirements_digest'] is None


def test_unknown_and_draft_requirements():
    assert 'REQ-001' in rules(check(full(goal='SWR-99: x')), 'blocker')
    assert 'REQ-002' in rules(check(full(goal='SWR-2: x')), 'blocker')
    qm = Trace(goal='SWR-99: tidy').tool('write_file', {'path': 'scripts/a.sh', 'content': 'x'})
    assert 'REQ-001' in rules(check(qm), 'warning')


def test_requirement_asil_escalates_and_flags_under_classification():
    t = Trace(goal='SWR-3: filter').edit('*** Update File: src/util/f.c\n+y\n').verify('unit_test', coverage={'statement': 1})
    report = check(t)
    assert report['asil'] == 'D' and report['edits'][0]['path_asil'] == 'QM'
    found = rules(report, 'blocker')
    assert {'REQ-003', 'REQ-004', 'REQ-005', 'VERIF-001'} <= found
    titles = {f['title'] for f in report['findings']}
    assert {'mcdc coverage not reported', 'branch coverage not reported'} <= titles


def test_wrong_component():
    t = full(goal='SWR-3: x', test='*** Update File: tests/steer/test_a.cpp\n+// SWR-3\n+EXPECT_TRUE(ok);\n')
    report = check(t)
    req4 = next(f for f in report['findings'] if f['rule'] == 'REQ-004')
    assert req4['paths'] == ['src/brake/torque.c'] and req4['severity'] == 'blocker'


@pytest.mark.parametrize('test_diff, verify, expected', [
    ('--- a/tests/brake/test_t.cpp\n+++ b/tests/brake/test_t.cpp\n+EXPECT_EQ(1, 1);\n', {}, 'none'),
    ('--- a/tests/brake/test_t.cpp\n+++ b/tests/brake/test_t.cpp\n+EXPECT_EQ(1, 1);\n', {'requirements': ['SWR-1']}, 'ok'),
    (TEST_LINKED, {}, 'ok'),
])
def test_requirement_test_link(test_diff, verify, expected):
    report = check(full(test=test_diff, **verify))
    assert ('REQ-005' in rules(report)) == (expected == 'none')


def test_verified_by_needs_a_passing_run():
    t = Trace(goal='SWR-4: x').edit(SRC).verify('unit_test', False)
    req5 = [f for f in check(t)['findings'] if f['rule'] == 'REQ-005']
    assert req5 and 'no unit test passed' in req5[0]['observation']
    assert 'REQ-005' not in rules(check(full(goal='SWR-4: x', test='+++ b/tests/brake/x.cpp\n+EXPECT_TRUE(a);\n')))


def test_implements_tag_rule():
    manifest = load_manifest({'components': [{'name': 'brake', 'asil': 'B', 'paths': ['src/brake']}],
                              'asil_requirements': {'B': {'implements_tag': True}}})
    untagged = check_session({'id': 't', 'events': full().events}, manifest, requirements=BASELINE)
    assert 'REQ-006' in rules(untagged, 'warning')
    tagged_src = SRC + '+    /* @implements SWR-1 */\n'
    tagged = check_session({'id': 't', 'events': full(src=tagged_src).events}, manifest, requirements=BASELINE)
    assert 'REQ-006' not in rules(tagged)


def test_preflight_decisions():
    b = load_baseline(BASELINE)
    assert preflight('src/brake/torque.c', ['SWR-1'], MANIFEST, b)['allowed'] is True
    denied = preflight('src/brake/torque.c', [], MANIFEST, b)
    assert not denied['allowed'] and 'must cite a requirement' in denied['reasons'][0]
    assert not preflight('src/brake/torque.c', ['SWR-99'], MANIFEST, b)['allowed']
    assert not preflight('src/brake/torque.c', ['SWR-2'], MANIFEST, b)['allowed']
    wrong = preflight('src/brake/torque.c', ['SWR-3'], MANIFEST, b)
    assert not wrong['allowed'] and wrong['asil'] == 'D'
    escalated = preflight('src/util/f.c', ['SWR-3'], MANIFEST, b)
    assert not escalated['allowed'] and escalated['path_asil'] == 'QM' and escalated['asil'] == 'D'
    qm = preflight('scripts/build.sh', [], MANIFEST, b)
    assert qm['allowed'] and qm['warnings']
    no_baseline = preflight('src/brake/torque.c', ['SWR-1'], MANIFEST)
    assert no_baseline['allowed'] and 'not cross-checked' in no_baseline['warnings'][0]


def _hook_env(tmp_path, **extra):
    manifest, reqs = tmp_path / 'm.json', tmp_path / 'r.json'
    manifest.write_text(json.dumps({'components': [{'name': 'brake', 'asil': 'B', 'paths': ['src/brake']}]}))
    reqs.write_text(json.dumps(BASELINE))
    return {'AGENT_TRACER_SAFETY_MANIFEST': str(manifest), 'AGENT_TRACER_REQUIREMENTS': str(reqs), **extra}


def test_hook_blocks_and_allows(tmp_path):
    event = {'tool_name': 'Edit', 'cwd': str(tmp_path), 'tool_input': {'file_path': str(tmp_path / 'src/brake/a.c')}}
    code, message = run_hook(event, _hook_env(tmp_path))
    assert code == 2 and 'must cite a requirement' in message
    assert run_hook(event, _hook_env(tmp_path, AGENT_SAFETY_REQUIREMENTS='SWR-1'))[0] == 0
    assert run_hook(event, _hook_env(tmp_path, AGENT_SAFETY_REQUIREMENTS='SWR-1, SWR-99'))[0] == 2
    (tmp_path / '.agent-safety.json').write_text(json.dumps({'requirements': ['SWR-1']}))
    assert run_hook(event, _hook_env(tmp_path))[0] == 0
    patch = {'tool_name': 'apply_patch', 'cwd': str(tmp_path),
             'tool_input': {'input': '*** Update File: src/brake/b.c\n+x\n*** Update File: docs/a.md\n+y\n'}}
    assert run_hook(patch, _hook_env(tmp_path, AGENT_SAFETY_REQUIREMENTS='SWR-2'))[0] == 2
    assert run_hook(event, {})[0] == 0  # not configured
    bad = _hook_env(tmp_path)
    bad['AGENT_TRACER_REQUIREMENTS'] = str(tmp_path / 'missing.json')
    assert run_hook(event, bad)[0] == 2  # fails closed


def test_jira_conversion(tmp_path, capsys):
    search = {'issues': [{'key': 'SWR-7', 'fields': {'summary': 'Clamp', 'status': {'name': 'Approved'},
                                                    'customfield_1': {'value': 'ASIL C'}, 'components': [{'name': 'brake'}],
                                                    'customfield_2': 'tests/a.cpp, tests/b.cpp'}},
                         {'key': 'SWR-8', 'fields': {'summary': 'Other', 'status': {'name': 'Draft'},
                                                    'customfield_1': None, 'components': [], 'customfield_2': ''}}]}
    out = from_jira(search, 'customfield_1', 'customfield_2')
    assert out['requirements'][0] == {'id': 'SWR-7', 'title': 'Clamp', 'status': 'Approved', 'asil': 'ASIL C',
                                      'components': ['brake'], 'verified_by': ['tests/a.cpp', 'tests/b.cpp']}
    b = load_baseline(out)
    assert b.get('SWR-7')['asil'] == 'C' and b.get('SWR-8')['asil'] is None and b.get('SWR-8')['verified_by'] == []
    src, dst = tmp_path / 'search.json', tmp_path / 'reqs.json'
    src.write_text(json.dumps(search))
    assert convert([str(src), '--asil-field', 'customfield_1', '-o', str(dst)]) == 0
    assert len(json.loads(dst.read_text())['requirements']) == 2
    capsys.readouterr()


def test_cli_and_api_with_requirements(tmp_path, monkeypatch, capsys):
    env = _hook_env(tmp_path)
    session = tmp_path / 's.json'
    session.write_text(json.dumps({'id': 's', 'events': full(goal='SWR-99: x').events}))
    assert cli([str(session), '--manifest', env['AGENT_TRACER_SAFETY_MANIFEST']]) == 0
    assert cli([str(session), '--manifest', env['AGENT_TRACER_SAFETY_MANIFEST'],
                '--requirements', env['AGENT_TRACER_REQUIREMENTS']]) == 1
    assert cli([str(session), '--requirements', str(tmp_path / 'missing.json')]) == 2
    capsys.readouterr()
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with TestClient(app) as client:
        body = client.post('/api/safety/preflight', json={'path': 'src/brake/a.c', 'requirement_ids': ['SWR-2']}).json()
        assert body['allowed'] is False and body['asil'] == 'B'
        assert client.post('/api/safety/preflight', json={'path': 'src/brake/a.c', 'requirement_ids': ['SWR-1']}).json()['allowed']
