"""python -m backend.safety -o: missing directories and write errors (no FastAPI needed)."""
import json

from backend.safety.__main__ import main as cli

MANIFEST = {'components': [{'name': 'brake', 'asil': 'B', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']}]}
SRC = '--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n-    out = req;\n+    out = clamp(req);\n'
TEST = '--- a/tests/brake/test_torque.cpp\n+++ b/tests/brake/test_torque.cpp\n+    EXPECT_EQ(clamp(9), 5);\n'


def session(sid, goal='SWR-1: fix clamp', test=True, verify=True, review=True):
    events = []

    def emit(kind, name, payload):
        events.append({'seq': len(events) + 1, 'kind': kind, 'name': name, 'call_id': None, 'payload': payload})

    emit('agent.start', 'agent', {'goal': {'id': 'g1', 'text': goal}, 'initiator': 'alice', 'model': 'm', 'harness': 'h'})
    emit('file.edit', 'apply_patch', {'diff': SRC})
    if test:
        emit('file.edit', 'apply_patch', {'diff': TEST})
    if verify:
        emit('verification.result', 'unit_test', {'type': 'unit_test', 'passed': True, 'tool': 'unit_test',
                                                  'qualified': True, 'coverage': {'statement': 100, 'branch': 1.0}})
        emit('verification.result', 'static_analysis', {'type': 'static_analysis', 'passed': True,
                                                        'tool': 'static_analysis', 'qualified': True})
    if review:
        emit('review.completed', 'review', {'reviewer': 'bob', 'approved': True})
    return {'id': sid, 'events': events}


def setup(tmp_path):
    manifest = tmp_path / 'm.json'
    manifest.write_text(json.dumps(MANIFEST))
    paths = {}
    for name, s in (('good', session('good')), ('bad', session('bad', goal='no id', test=False, verify=False,
                                                              review=False)),
                    ('pending', session('pending', test=False, review=False))):
        paths[name] = tmp_path / f'{name}.json'
        paths[name].write_text(json.dumps(s))
    return ['--manifest', str(manifest)], {k: str(v) for k, v in paths.items()}


def test_sessions_give_the_expected_verdicts(tmp_path):
    common, p = setup(tmp_path)
    assert cli([p['good'], *common]) == 0
    assert cli([p['good'], p['bad'], *common]) == 1
    assert cli([p['pending'], *common]) == 0
    assert cli([p['pending'], *common, '--require-review']) == 1


def test_output_into_missing_directory_is_created(tmp_path, capsys):
    common, p = setup(tmp_path)
    out = tmp_path / 'reports' / 'ci' / 'safety.json'
    assert cli([p['good'], *common, '--format', 'json', '-o', str(out)]) == 0
    assert json.loads(out.read_text())['verdict'] == 'pass'
    assert 'verdict pass' in capsys.readouterr().out


def test_unwritable_output_exits_nonzero_with_clear_error_and_verdict(tmp_path, capsys):
    common, p = setup(tmp_path)
    target = tmp_path / 'is_a_dir'
    target.mkdir()
    # A passing gate whose report can't be written must not exit 0 (nor 1, which means "gate failed").
    assert cli([p['good'], *common, '-o', str(target)]) == 2
    err = capsys.readouterr().err
    assert 'error: cannot write report to' in err and 'verdict pass (report not written)' in err
    # A failing gate keeps exit 1 even when the report can't be written.
    assert cli([p['good'], p['bad'], *common, '-o', str(target)]) == 1
    assert 'verdict fail (report not written)' in capsys.readouterr().err
    # So does a pending review under --require-review.
    assert cli([p['pending'], *common, '--require-review', '-o', str(target)]) == 1
    assert 'verdict pending_review (report not written)' in capsys.readouterr().err
