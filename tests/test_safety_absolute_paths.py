"""Absolute edit paths (as Claude Code's Edit/Write tools send them) must map to manifest components.

Manifest patterns are repository-relative (``src/steering/*``). Before the fix an edit to
``/work/app/src/steering/ctl.c`` in a session whose cwd is ``/work/app`` was classified as
unmapped default-ASIL (QM) code, so an ASIL D change passed the ISO 26262 gate with no
findings and the HIL perf gate reported no runtime impact.
"""
from backend.perf.check import check_session as perf_check
from backend.safety import check_session, classify_path, load_manifest

MANIFEST = load_manifest({'components': [
    {'name': 'steer', 'asil': 'D', 'paths': ['src/steer/*'], 'test_paths': ['tests/steer/*']},
]})


def _session(path, metadata=None, **start):
    events = []

    def emit(kind, name, payload, call_id=None):
        events.append({'seq': len(events) + 1, 'kind': kind, 'name': name, 'call_id': call_id, 'payload': payload})

    emit('agent.start', 'agent', {'goal': 'SWR-1: clamp angle', 'model': 'm', 'harness': 'h', **start})
    emit('tool.before', 'Edit', {'arguments': {'file_path': path, 'old_string': 'a = x;',
                                               'new_string': 'for (int i = 0; i < n; i++) { v.push_back(x); }'}}, 'c1')
    emit('tool.after', 'Edit', {'result': 'ok'}, 'c1')
    return {'id': 's', 'events': events, 'metadata': metadata or {}}


def test_absolute_edit_path_under_session_cwd_keeps_its_asil():
    report = check_session(_session('/work/app/src/steer/ctl.c', {'cwd': '/work/app'}), MANIFEST)
    edit = report['edits'][0]
    assert (edit['path'], edit['component'], edit['asil']) == ('src/steer/ctl.c', 'steer', 'D')
    assert report['asil'] == 'D'
    assert report['verdict'] == 'fail'
    assert 'VERIF-001' in {f['rule'] for f in report['findings']}


def test_project_root_on_agent_start_is_used():
    report = check_session(_session('/repo/src/steer/ctl.c', project_root='/repo'), MANIFEST)
    assert report['edits'][0]['component'] == 'steer'


def test_absolute_path_outside_root_is_left_alone():
    report = check_session(_session('/elsewhere/src/steer/ctl.c', {'cwd': '/work/app'}), MANIFEST)
    assert report['edits'][0]['component'] is None


def test_classify_path_root_argument_and_windows_paths():
    assert classify_path('/work/app/src/steer/a.c', MANIFEST, '/work/app/')['asil'] == 'D'
    assert classify_path('C:\\Work\\App\\src\\steer\\a.c', MANIFEST, 'c:\\work\\app')['component'] == 'steer'
    assert classify_path('src/steer/a.c', MANIFEST, '/work/app')['component'] == 'steer'


def test_relative_to_root_edges():
    from backend.safety.manifest import relative_to_root

    assert relative_to_root('/work/apps/x.c', '/work/app') == '/work/apps/x.c'  # sibling dir, not a prefix match
    assert relative_to_root('/work/app/./src/../src/x.c', '/work/app') == 'src/x.c'
    assert relative_to_root('/work/app/x.c', None) == '/work/app/x.c'
    assert relative_to_root('/work/app/x.c', 'relative/root') == '/work/app/x.c'


def test_perf_gate_sees_runtime_impact_for_absolute_paths():
    manifest = {'tasks': [{'name': 'steer_10ms', 'paths': ['src/steer'], 'scenarios': ['s1']}]}
    report = perf_check(_session('/work/app/src/steer/ctl.c', {'cwd': '/work/app'}), manifest)
    assert [t['task'] for t in report['impact']['tasks']] == ['steer_10ms']
    assert report['verdict'] != 'no_runtime_impact'
