"""Pre-edit gate wording for untraced edits below blocking_asil (no FastAPI needed)."""
from backend.safety import check_session, load_manifest, preflight
from backend.safety.hook import run as run_hook

MANIFEST = load_manifest({'blocking_asil': 'B', 'components': [
    {'name': 'tools', 'asil': 'QM', 'paths': ['tools']},
    {'name': 'hmi', 'asil': 'A', 'paths': ['src/hmi']},
    {'name': 'brake', 'asil': 'B', 'paths': ['src/brake']},
]})


def test_qm_and_below_blocking_edits_are_not_told_they_must_cite():
    for path, asil in (('tools/gen.py', 'QM'), ('README.md', 'QM'), ('src/hmi/menu.c', 'A')):
        result = preflight(path, [], MANIFEST)
        assert result['allowed'] and not result['reasons']
        assert len(result['warnings']) == 1
        warning = result['warnings'][0]
        assert 'must cite' not in warning, warning
        assert f'ASIL {asil}' in warning and 'below blocking_asil B' in warning
        assert 'allowed' in warning and 'TRACE-001' in warning


def test_blocking_edit_still_requires_a_requirement_id():
    result = preflight('src/brake/torque.c', None, MANIFEST)
    assert not result['allowed'] and not result['warnings']
    assert result['reasons'] == ['src/brake/torque.c is ASIL B code; the session must cite a requirement ID '
                                 'before editing it.']


def test_cited_id_clears_the_untraced_warning():
    assert preflight('tools/gen.py', ['SWR-1'], MANIFEST)['warnings'] == []


def test_warning_matches_the_post_session_trace_finding():
    # The gate promises a TRACE-001 warning; the session check must actually report one for the same edit.
    events = [
        {'seq': 1, 'ts': 1.0, 'kind': 'agent.start', 'name': 'agent', 'payload': {'goal': 'tidy the generator'}},
        {'seq': 2, 'ts': 2.0, 'kind': 'file.edit', 'name': 'edit',
         'payload': {'path': 'tools/gen.py', 'added': ['x = 1'], 'removed': []}},
    ]
    report = check_session({'id': 's', 'events': events}, MANIFEST)
    trace = [f for f in report['findings'] if f['rule'] == 'TRACE-001']
    assert trace and trace[0]['severity'] == 'warning'


def test_hook_allows_and_explains(tmp_path):
    manifest = tmp_path / 'm.json'
    manifest.write_text('{"components": [{"name": "tools", "asil": "QM", "paths": ["tools"]}]}')
    code, message = run_hook({'cwd': str(tmp_path), 'tool_input': {'file_path': str(tmp_path / 'tools' / 'gen.py')}},
                             env={'AGENT_TRACER_SAFETY_MANIFEST': str(manifest)})
    assert code == 0
    assert 'must cite' not in message and 'below blocking_asil A' in message
