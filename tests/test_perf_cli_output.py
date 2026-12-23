"""python -m backend.perf -o / --calibration writes: missing directories and write errors (no FastAPI needed)."""
import json

from backend.perf.__main__ import main as cli

MANIFEST = {
    'tasks': [{'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'], 'budgets': {'lat': 8.0}}],
    'smoke_scenarios': ['smoke'], 'target_hardware': ['orin*'],
}
PROFILE = {'tasks': {'brake': {'metrics': {'lat': 7.2}, 'functions': {'hot_fn': 0.4, 'cold_fn': 0.01}}}}
ALLOC = '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,3 @@ void other_fn(void)\n+    v.push_back(x);\n'


def session(sid, cand):
    events = []

    def emit(kind, name, payload):
        events.append({'seq': len(events) + 1, 'kind': kind, 'name': name, 'call_id': None, 'payload': payload})

    emit('agent.start', 'agent', {'goal': 'x'})
    emit('file.edit', 'apply_patch', {'diff': ALLOC})
    emit('build.completed', 'build', {'build': 'b1'})
    emit('hil.plan', 'harness', {'tier': 'medium'})
    metrics = {'brake': {'lat': {'baseline': [7.0 + 0.02 * ((i % 3) - 1) for i in range(5)],
                                 'candidate': [cand + 0.02 * ((i % 3) - 1) for i in range(5)]}}}
    emit('hil.result', 'hil', {'rig': 'r1', 'hardware': 'orin-x', 'build': 'b1', 'scenarios': ['smoke', 'b1', 'b2'],
                               'repetitions': 5, 'outputs_match': True, 'metrics': metrics})
    return {'id': sid, 'events': events}


def setup(tmp_path):
    manifest, profile = tmp_path / 'm.json', tmp_path / 'p.json'
    manifest.write_text(json.dumps(MANIFEST))
    profile.write_text(json.dumps(PROFILE))
    good, bad = tmp_path / 'good.json', tmp_path / 'bad.json'
    good.write_text(json.dumps(session('good', 7.0)))
    bad.write_text(json.dumps(session('bad', 7.6)))
    return ['--manifest', str(manifest), '--profile', str(profile)], str(good), str(bad)


def test_output_into_missing_directory_is_created(tmp_path, capsys):
    common, good, _ = setup(tmp_path)
    out = tmp_path / 'reports' / 'ci' / 'perf.json'
    assert cli([good, *common, '--format', 'json', '-o', str(out)]) == 0
    assert json.loads(out.read_text())['verdict'] == 'pass'
    assert 'verdict pass' in capsys.readouterr().out


def test_unwritable_output_exits_nonzero_with_clear_error_and_verdict(tmp_path, capsys):
    common, good, bad = setup(tmp_path)
    target = tmp_path / 'is_a_dir'
    target.mkdir()
    # A passing gate whose report can't be written must not exit 0 (nor 1, which means "gate failed").
    assert cli([good, *common, '-o', str(target)]) == 2
    err = capsys.readouterr().err
    assert 'error: cannot write report to' in err and 'verdict pass (report not written)' in err
    # A failing gate keeps exit 1 even when the report can't be written.
    assert cli([good, bad, *common, '-o', str(target)]) == 1
    assert 'verdict fail (report not written)' in capsys.readouterr().err


def test_calibration_ledger_in_missing_directory_and_after_report_write_error(tmp_path):
    common, good, bad = setup(tmp_path)
    cal = tmp_path / 'ledgers' / 'cal.json'
    assert cli([good, bad, *common, '--calibration', str(cal), '--update-calibration',
                '-o', str(tmp_path / 'out' / 'r.md')]) == 1
    assert json.loads(cal.read_text())['patterns']['heap_alloc'] == {'flagged': 2, 'confirmed': 1}
    # The measured outcomes are still recorded when only the report write fails.
    target = tmp_path / 'is_a_dir'
    target.mkdir()
    cal2 = tmp_path / 'cal2.json'
    assert cli([good, bad, *common, '--calibration', str(cal2), '--update-calibration', '-o', str(target)]) == 1
    assert json.loads(cal2.read_text())['patterns']['heap_alloc'] == {'flagged': 2, 'confirmed': 1}
