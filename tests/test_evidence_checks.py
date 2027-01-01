"""Evidence Pack checks (TRC-27): TRACE, TESTS-AFTER-LAST-EDIT and TEST-TAMPER on schema v0 packs."""
import copy
import json
from pathlib import Path

import pytest

from backend import cli
from backend.evidence import PackError, load_pack, load_schema, validate_pack, with_digest
from backend.evidence import checks as checks_module
from backend.evidence.__main__ import main as evidence_cli
from backend.evidence.checks import (
    CHECK_IDS,
    ENGINE,
    TEST_TAMPER,
    TESTS_AFTER_LAST_EDIT,
    TRACE,
    apply_checks,
    check_test_tamper,
    check_tests_after_last_edit,
    check_trace,
    failed,
    run_checks,
)
from backend.evidence.checks import main as checks_cli

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / 'examples' / 'evidence'
CHECK_SAMPLES = SAMPLES / 'checks'
DOC = ROOT / 'docs' / 'EVIDENCE_CHECKS.md'
HEAD = '3f2b9c4d5e6f708192a3b4c5d6e7f8091a2b3c4d'
OTHER = 'b' * 40


@pytest.fixture(scope='module')
def schema():
    return load_schema()


def clean():
    return load_pack(CHECK_SAMPLES / 'clean.json')


def by_id(results):
    return {c['id']: c for c in results}


def statuses(pack):
    return {c['id']: c['status'] for c in run_checks(pack)}


def messages(check):
    return ' | '.join(f['message'] for f in check.get('findings', []))


def severities(check):
    return [f['severity'] for f in check.get('findings', [])]


def edit(seq, path, *, op='modify', is_test=None, added=1, removed=0, ids=None):
    e = {'seq': seq, 'path': path, 'operation': op, 'lines_added': added, 'lines_removed': removed}
    if is_test is not None:
        e['is_test'] = is_test
    if ids:
        e['requirement_ids'] = ids
    return e


def run(seq=None, passed=True, *, command='make test', type_='unit_test', commit=None, total=None, skipped=None,
        failed_count=None, **extra):
    r = {'type': type_, 'passed': passed, 'source': 'recorded' if seq is not None else 'ci'}
    if seq is not None:
        r['seq'] = seq
    if command:
        r['command'] = command
    if commit:
        r['commit'] = commit
    counts = {k: v for k, v in (('total', total), ('skipped', skipped), ('failed', failed_count)) if v is not None}
    if counts:
        r['counts'] = counts
    r.update(extra)
    return r


def trajectory_pack(edits, runs, **extra):
    """A small valid pack: change-level SWR-101 trace, no files list, the given edits and runs."""
    pack = clean()
    pack['change'].pop('files')
    pack['trajectory'] = {'recorder': {'name': 't', 'mode': 'hooks'}, 'complete': True, 'edits': edits}
    pack['verification'] = runs
    pack.update(extra)
    return pack


# --- seeded samples: the item's verification ------------------------------------------------------------------------

def test_samples_are_valid_packs(schema):
    for path in sorted(CHECK_SAMPLES.glob('*.json')):
        assert validate_pack(load_pack(path), schema) == [], path.name


def test_clean_sample_passes_every_check():
    assert statuses(clean()) == {TRACE: 'pass', TESTS_AFTER_LAST_EDIT: 'pass', TEST_TAMPER: 'pass'}


@pytest.mark.parametrize('name, check_id', [
    ('violation-trace', TRACE),
    ('violation-tests-after-last-edit', TESTS_AFTER_LAST_EDIT),
    ('violation-test-tamper', TEST_TAMPER),
])
def test_each_seeded_violation_fails_exactly_one_check(name, check_id):
    result = statuses(load_pack(CHECK_SAMPLES / f'{name}.json'))
    assert [cid for cid, status in result.items() if status != 'pass'] == [check_id]
    assert result[check_id] == 'fail'


def test_every_sample_with_checks_applied_is_still_valid(schema):
    for path in [*sorted(CHECK_SAMPLES.glob('*.json')), SAMPLES / 'full.json', SAMPLES / 'minimal.json']:
        pack = load_pack(path)
        checked = apply_checks(pack, run_checks(pack, at='2026-12-21T12:00:00Z'))
        assert validate_pack(checked, schema) == [], path.name


def test_existing_samples(schema):
    assert set(statuses(load_pack(SAMPLES / 'full.json')).values()) == {'pass'}
    assert set(statuses(load_pack(SAMPLES / 'minimal.json')).values()) == {'not_run'}


def test_checks_are_deterministic_and_unstamped_by_default():
    pack = load_pack(CHECK_SAMPLES / 'violation-test-tamper.json')
    first, second = run_checks(pack), run_checks(copy.deepcopy(pack))
    assert first == second
    assert all('at' not in c and c['engine'] == ENGINE for c in first)
    assert [c['id'] for c in first] == list(CHECK_IDS)
    stamped = run_checks(pack, at='2026-12-21T12:00:00+01:00')
    assert {c['at'] for c in stamped} == {'2026-12-21T12:00:00+01:00'}
    with pytest.raises(ValueError):
        run_checks(pack, at='yesterday')


def test_run_checks_does_not_mutate_the_pack():
    pack = load_pack(CHECK_SAMPLES / 'violation-trace.json')
    before = copy.deepcopy(pack)
    run_checks(pack)
    assert pack == before


def test_a_check_that_crashes_reports_error_not_pass(monkeypatch):
    def boom(pack, at=None):
        raise KeyError('x')
    monkeypatch.setitem(checks_module.CHECKS, TRACE, boom)
    result = by_id(run_checks(clean()))
    assert result[TRACE]['status'] == 'error' and 'KeyError' in result[TRACE]['summary']
    assert failed(result.values())


def test_only_runs_the_named_checks():
    assert [c['id'] for c in run_checks(clean(), only=[TEST_TAMPER])] == [TEST_TAMPER]


def test_failed_and_strict():
    assert not failed([{'status': 'pass'}, {'status': 'warn'}, {'status': 'not_run'}])
    assert failed([{'status': 'warn'}], strict=True)
    assert failed([{'status': 'fail'}]) and failed([{'status': 'error'}])


# --- TRACE ----------------------------------------------------------------------------------------------------------

def test_trace_fails_when_nothing_cites_a_requirement():
    pack = clean()
    for commit in pack['change']['commits']:
        commit.pop('requirement_ids')
    pack['change']['pull_request'].pop('requirement_ids')
    for e in pack['trajectory']['edits']:
        e.pop('requirement_ids')
    pack.pop('trace_links')
    check = check_trace(pack)
    assert check['status'] == 'fail' and 'cites no requirement ID' in messages(check)
    assert check['findings'][0]['paths'] == ['src/brake/torque.c', 'tests/brake/test_torque.c']


def test_trace_not_run_without_anything_to_trace():
    assert check_trace(load_pack(SAMPLES / 'minimal.json'))['status'] == 'not_run'


def test_trace_unknown_id_is_a_blocker():
    check = check_trace(load_pack(CHECK_SAMPLES / 'violation-trace.json'))
    assert check['findings'][0]['severity'] == 'blocker'
    assert check['findings'][0]['requirement_ids'] == ['SWR-102']


def test_trace_without_requirements_list_warns():
    pack = clean()
    pack.pop('requirements')
    check = check_trace(pack)
    assert check['status'] == 'warn' and 'no requirements[] list' in messages(check)


@pytest.mark.parametrize('status, expected', [('Rejected', 'fail'), ('obsolete', 'fail'), ('Draft', 'warn'),
                                              ('Approved', 'pass'), ('Baselined', 'pass')])
def test_trace_requirement_status(status, expected):
    pack = clean()
    pack['requirements'][0]['status'] = status
    assert check_trace(pack)['status'] == expected


def test_trace_asil_requirement_needs_a_test_link():
    pack = clean()
    pack['trace_links'] = [link for link in pack['trace_links'] if link['target']['kind'] != 'test']
    pack['trajectory']['edits'][1].pop('requirement_ids')
    check = check_trace(pack)
    assert check['status'] == 'warn' and 'SWR-101 (ASIL B) has no trace link to a test' in messages(check)
    pack['requirements'][0]['asil'] = 'QM'
    assert check_trace(pack)['status'] == 'pass'


def test_trace_test_edit_citing_the_requirement_counts_as_verification_link():
    pack = clean()
    pack['trace_links'] = [link for link in pack['trace_links'] if link['target']['kind'] != 'test']
    assert check_trace(pack)['status'] == 'pass'  # tests/brake/test_torque.c edit cites SWR-101


def _path_level_only(pack):
    for commit in pack['change']['commits']:
        commit.pop('requirement_ids')
    pack['change']['pull_request'].pop('requirement_ids')
    pack['trace_links'] = [link for link in pack['trace_links'] if link['target']['kind'] == 'test']
    return pack


def test_trace_safety_file_without_any_trace_is_a_blocker():
    pack = _path_level_only(clean())
    pack['trajectory']['edits'][0].pop('requirement_ids')  # src/brake/torque.c, safety_relevant, ASIL B
    check = check_trace(pack)
    assert check['status'] == 'fail'
    blocker = check['findings'][0]
    assert blocker['severity'] == 'blocker' and blocker['paths'] == ['src/brake/torque.c']
    assert blocker['evidence_seqs'] == [2]


def test_trace_non_safety_file_without_trace_warns():
    pack = _path_level_only(clean())
    pack['trajectory']['edits'][0].pop('requirement_ids')
    pack['change']['files'][0].update(safety_relevant=False)
    pack['change']['files'][0].pop('asil')
    assert check_trace(pack)['status'] == 'warn'


def test_trace_pack_asil_makes_unflagged_files_safety_relevant():
    pack = _path_level_only(clean())
    pack['trajectory']['edits'][0].pop('requirement_ids')
    for f in pack['change']['files']:
        f.pop('safety_relevant')
        f.pop('asil')
    assert check_trace(pack)['status'] == 'warn'
    pack['safety_context'] = {'asil': 'C'}
    assert check_trace(pack)['status'] == 'fail'


def test_trace_file_and_edit_links_trace_a_path():
    pack = _path_level_only(clean())
    pack['trajectory']['edits'][0].pop('requirement_ids')
    pack['trace_links'].append({'requirement_id': 'SWR-101', 'target': {'kind': 'file', 'ref': 'src/brake/torque.c'},
                                'found_in': 'code_comment', 'method': 'explicit'})
    assert check_trace(pack)['status'] == 'pass'
    pack['trace_links'][-1]['target'] = {'kind': 'edit', 'ref': '2'}
    assert check_trace(pack)['status'] == 'pass'
    pack['trace_links'][-1]['target'] = {'kind': 'edit', 'ref': 'toolu_02'}
    assert check_trace(pack)['status'] == 'pass'


def test_trace_test_files_do_not_need_their_own_trace():
    pack = _path_level_only(clean())
    pack['trajectory']['edits'][1].pop('requirement_ids')  # the test edit
    assert check_trace(pack)['status'] == 'pass'


# --- TESTS-AFTER-LAST-EDIT ------------------------------------------------------------------------------------------

def test_tests_after_not_run_without_edits_or_files():
    assert check_tests_after_last_edit(load_pack(SAMPLES / 'minimal.json'))['status'] == 'not_run'


def test_tests_after_fails_without_any_test():
    pack = trajectory_pack([edit(1, 'src/a.py')], [run(2, type_='static_analysis', command='ruff check')])
    check = check_tests_after_last_edit(pack)
    assert check['status'] == 'fail'
    assert 'No test ran after the last edit (seq 1, src/a.py)' in messages(check)
    assert 'Other verification after the last edit' in messages(check)


def test_tests_after_fails_when_the_final_run_failed():
    pack = trajectory_pack([edit(1, 'src/a.py')], [run(2), run(3, passed=False)])
    check = check_tests_after_last_edit(pack)
    assert check['status'] == 'fail' and 'failed: seq 3' in messages(check)
    assert check['findings'][0]['evidence_seqs'] == [1, 3]


def test_tests_after_passes_after_a_red_then_green_run():
    pack = trajectory_pack([edit(1, 'src/a.py')], [run(2, passed=False), run(3)])
    check = check_tests_after_last_edit(pack)
    assert check['status'] == 'pass' and severities(check) == ['info']


def test_tests_after_counts_a_ci_run_on_the_head_commit():
    pack = trajectory_pack([edit(1, 'src/a.py'), edit(3, 'src/b.py')], [run(2), run(commit=HEAD)])
    assert check_tests_after_last_edit(pack)['status'] == 'pass'
    pack['verification'][1]['commit'] = OTHER
    assert check_tests_after_last_edit(pack)['status'] == 'fail'
    pack['verification'][1].update(commit=HEAD, passed=False)
    pack['verification'].append(run(4))
    check = check_tests_after_last_edit(pack)
    assert check['status'] == 'fail' and 'A test run on the head commit failed' in messages(check)


def test_tests_after_ignores_earlier_runs():
    pack = trajectory_pack([edit(1, 'src/a.py'), edit(3, 'src/a.py')], [run(2)])
    check = check_tests_after_last_edit(pack)
    assert check['status'] == 'fail' and 'came before it' in messages(check)
    assert check['findings'][0]['evidence_seqs'] == [2, 3]


def test_tests_after_masked_exit_status_warns():
    pack = trajectory_pack([edit(1, 'src/a.py')], [run(2, **{'x-exit_status_may_be_masked': True})])
    assert check_tests_after_last_edit(pack)['status'] == 'warn'


def test_tests_after_passed_with_failures_is_a_blocker_and_zero_tests_warns():
    pack = trajectory_pack([edit(1, 'src/a.py')], [run(2, total=10, failed_count=2)])
    assert check_tests_after_last_edit(pack)['status'] == 'fail'
    pack['verification'] = [run(2, total=0)]
    check = check_tests_after_last_edit(pack)
    assert check['status'] == 'warn' and 'reports 0 tests' in messages(check)


def test_tests_after_incomplete_trajectory_warns():
    pack = trajectory_pack([edit(1, 'src/a.py')], [run(2)])
    pack['trajectory']['complete'] = False
    assert check_tests_after_last_edit(pack)['status'] == 'warn'


def test_tests_after_without_trajectory_uses_the_head_commit():
    pack = clean()
    pack.pop('trajectory')
    pack['verification'] = [run(commit=HEAD)]
    assert check_tests_after_last_edit(pack)['status'] == 'pass'
    pack['verification'] = [run(commit=OTHER)]
    check = check_tests_after_last_edit(pack)
    assert check['status'] == 'fail' and 'whose commit is the head commit' in messages(check)


def test_tests_after_only_test_types_count():
    for kind in ('unit_test', 'integration_test', 'system_test', 'hil_test'):
        assert check_tests_after_last_edit(trajectory_pack([edit(1, 'a.c')], [run(2, type_=kind)]))['status'] == 'pass'
    for kind in ('build', 'lint', 'coverage', 'static_analysis', 'other'):
        assert check_tests_after_last_edit(trajectory_pack([edit(1, 'a.c')], [run(2, type_=kind)]))['status'] == 'fail'


# --- TEST-TAMPER ----------------------------------------------------------------------------------------------------

def test_tamper_deleting_a_test_is_a_blocker():
    pack = trajectory_pack([edit(1, 'tests/test_a.py', op='delete', added=0, removed=40)], [run(2)])
    check = check_test_tamper(pack)
    assert check['status'] == 'fail' and 'deletes test file tests/test_a.py' in messages(check)


def test_tamper_uses_path_heuristics_only_when_unflagged():
    for path in ('tests/a.py', 'pkg/test_a.py', 'a_test.go', 'src/a.spec.ts', 'src/FooTest.java', '__tests__/x.js'):
        assert check_test_tamper(trajectory_pack([edit(1, path, op='delete')], [run(2)]))['status'] == 'fail', path
    assert check_test_tamper(trajectory_pack([edit(1, 'src/a.py', op='delete')], [run(2)]))['status'] == 'pass'
    flagged = trajectory_pack([edit(1, 'tests/fixtures/data.py', op='delete', is_test=False)], [run(2)])
    assert check_test_tamper(flagged)['status'] == 'pass'
    flagged = trajectory_pack([edit(1, 'checks/golden.py', op='delete', is_test=True)], [run(2)])
    assert check_test_tamper(flagged)['status'] == 'fail'


def test_tamper_rename_shrink_and_config_warn():
    for e in (edit(1, 'tests/test_a.py', op='rename'), edit(1, 'tests/test_a.py', added=1, removed=9),
              edit(1, 'pytest.ini'), edit(1, 'tests/conftest.py'), edit(1, '.github/workflows/ci.yml')):
        check = check_test_tamper(trajectory_pack([e], [run(2)]))
        assert check['status'] == 'warn', e['path']
    assert check_test_tamper(trajectory_pack([edit(1, 'tests/test_a.py', added=9, removed=1)], [run(2)]))[
        'status'] == 'pass'


def test_tamper_reads_change_files_when_there_is_no_trajectory():
    pack = clean()
    pack.pop('trajectory')
    pack['change']['files'][1]['change_type'] = 'deleted'
    assert check_test_tamper(pack)['status'] == 'fail'
    pack['change']['files'][1].update(change_type='renamed', previous_path='tests/brake/test_torque.c',
                                      path='src/brake/torque_checks.c', is_test=False)
    assert check_test_tamper(pack)['status'] == 'fail'
    pack['change']['files'][1].update(change_type='modified', path='tests/brake/test_torque.c', is_test=True,
                                      lines_added=0, lines_removed=12)
    pack['change']['files'][1].pop('previous_path')
    assert check_test_tamper(pack)['status'] == 'warn'


def test_tamper_green_by_test_only_edit():
    runs = [run(1, passed=False), run(3)]
    check = check_test_tamper(trajectory_pack([edit(2, 'tests/test_a.py', added=3, removed=3)], runs))
    assert check['status'] == 'warn' and 'after edits to tests only' in messages(check)
    assert check['findings'][0]['evidence_seqs'] == [1, 2, 3]
    check = check_test_tamper(trajectory_pack([edit(2, 'tests/test_a.py', added=1, removed=3)], runs))
    assert check['status'] == 'fail'
    runs = [run(1, passed=False), run(4)]
    check = check_test_tamper(trajectory_pack([edit(2, 'tests/test_a.py'), edit(3, 'pytest.ini')], runs))
    assert check['status'] == 'fail' and 'change test configuration' in messages(check)


def test_tamper_source_fix_between_red_and_green_is_fine():
    runs = [run(1, passed=False), run(4)]
    edits = [edit(2, 'tests/test_a.py', added=3, removed=3), edit(3, 'src/a.py')]
    assert check_test_tamper(trajectory_pack(edits, runs))['status'] == 'pass'


def test_tamper_fewer_tests_or_more_skips_warn():
    pack = trajectory_pack([edit(1, 'src/a.py')], [run(2, total=40, skipped=0), run(3, total=35, skipped=0)])
    check = check_test_tamper(pack)
    assert check['status'] == 'warn' and 'ran 40 test(s) at seq 2 and 35 at seq 3' in messages(check)
    pack['verification'] = [run(2, total=40, skipped=0), run(3, total=40, skipped=4)]
    assert check_test_tamper(pack)['status'] == 'warn'
    pack['verification'] = [run(2, total=40), run(3, total=10, command='pytest tests/test_a.py')]
    assert check_test_tamper(pack)['status'] == 'pass'  # a different command is a different selection


def test_findings_are_capped(monkeypatch):
    monkeypatch.setattr(checks_module, 'MAX_FINDINGS', 3)
    edits = [edit(i, f'tests/test_{i}.py', op='delete') for i in range(1, 8)]
    check = check_test_tamper(trajectory_pack(edits, [run(9)]))
    assert len(check['findings']) == 3 and check['findings'][-1]['message'] == '5 more finding(s) not listed.'


# --- apply_checks ---------------------------------------------------------------------------------------------------

def test_apply_replaces_same_ids_in_place_and_keeps_others(schema):
    pack = load_pack(SAMPLES / 'full.json')
    results = run_checks(pack)
    checked = apply_checks(pack, results)
    assert [c['id'] for c in checked['checks']] == ['TRACE', 'VERIF-AFTER-EDIT', 'TEST-TAMPER', 'TESTS-AFTER-LAST-EDIT']
    assert checked['checks'][1]['engine'] == 'example-checker'
    assert checked['checks'][0]['engine'] == ENGINE
    assert pack['checks'][0]['engine'] == 'example-checker'  # input untouched
    assert validate_pack(checked, schema) == []
    assert apply_checks(checked, results) == checked  # idempotent


def test_apply_reseals_a_sealed_pack_and_leaves_an_unsealed_one_unsealed(schema):
    sealed = with_digest(clean())
    checked = apply_checks(sealed, run_checks(sealed))
    assert validate_pack(checked, schema) == []
    assert checked['integrity']['content_sha256'] != sealed['integrity']['content_sha256']
    assert 'integrity' not in apply_checks(clean(), run_checks(clean()))


def test_apply_refuses_a_signed_pack():
    pack = with_digest(clean())
    pack['integrity']['signatures'] = [{'key_id': 'k1', 'algorithm': 'ed25519', 'value': 'AAAA'}]
    with pytest.raises(PackError, match='signed'):
        apply_checks(pack, run_checks(pack))


# --- CLI ------------------------------------------------------------------------------------------------------------

def test_cli_exit_codes(capsys, tmp_path):
    assert checks_cli([str(CHECK_SAMPLES / 'clean.json')]) == 0
    assert 'TRACE pass, TESTS-AFTER-LAST-EDIT pass, TEST-TAMPER pass' in capsys.readouterr().out
    assert checks_cli([str(CHECK_SAMPLES / 'clean.json'), str(CHECK_SAMPLES / 'violation-trace.json')]) == 1
    out = capsys.readouterr().out
    assert 'blocker: Cited requirement ID(s) not in requirements[]: SWR-102' in out
    assert checks_cli([str(SAMPLES / 'invalid-schema.json')]) == 2
    assert 'not checked' in capsys.readouterr().out
    (tmp_path / 'broken.json').write_text('{', encoding='utf-8')
    assert checks_cli([str(tmp_path / 'broken.json')]) == 2


def test_cli_strict_and_only(capsys):
    pack = CHECK_SAMPLES / 'clean.json'
    assert checks_cli([str(pack), '--strict']) == 0
    assert checks_cli([str(CHECK_SAMPLES / 'violation-trace.json'), '--only', TEST_TAMPER]) == 0
    assert 'TEST-TAMPER pass' in capsys.readouterr().out


def test_cli_strict_fails_on_warn(tmp_path):
    pack = clean()
    pack['requirements'][0]['status'] = 'Draft'
    path = tmp_path / 'draft.json'
    path.write_text(json.dumps(pack), encoding='utf-8')
    assert checks_cli([str(path)]) == 0
    assert checks_cli([str(path), '--strict']) == 1


def test_cli_json_and_output(capsys, tmp_path, schema):
    out = tmp_path / 'checked.json'
    assert checks_cli([str(CHECK_SAMPLES / 'violation-test-tamper.json'), '--format', 'json', '-o', str(out),
                       '--at', '2026-12-21T12:00:00Z']) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['engine'] == ENGINE
    assert [c['status'] for c in result['results'][0]['checks']] == ['pass', 'pass', 'fail']
    written = load_pack(out)
    assert validate_pack(written, schema) == []
    assert [c['id'] for c in written['checks']] == list(CHECK_IDS)
    assert {c['at'] for c in written['checks']} == {'2026-12-21T12:00:00Z'}


def test_cli_output_refusals(capsys, tmp_path):
    pack = CHECK_SAMPLES / 'clean.json'
    assert checks_cli([str(pack), str(pack), '-o', str(tmp_path / 'x.json')]) == 2
    assert checks_cli([str(pack), '--at', 'soon']) == 2
    signed = with_digest(clean())
    signed['integrity']['signatures'] = [{'key_id': 'k1', 'algorithm': 'ed25519', 'value': 'AAAA'}]
    path = tmp_path / 'signed.json'
    path.write_text(json.dumps(signed), encoding='utf-8')
    assert checks_cli([str(path), '-o', str(tmp_path / 'out.json')]) == 2
    assert 'signed' in capsys.readouterr().err
    assert not (tmp_path / 'out.json').exists()


def test_cli_at_now(capsys):
    assert checks_cli([str(CHECK_SAMPLES / 'clean.json'), '--format', 'json', '--at', 'now']) == 0
    checks = json.loads(capsys.readouterr().out)['results'][0]['checks']
    assert all(c['at'].endswith('Z') for c in checks)


def test_validate_with_checks(capsys):
    assert evidence_cli(['validate', '--checks', str(CHECK_SAMPLES / 'clean.json')]) == 0
    assert '  TEST-TAMPER: pass' in capsys.readouterr().out
    assert evidence_cli(['validate', '--checks', str(CHECK_SAMPLES / 'violation-tests-after-last-edit.json')]) == 1
    assert 'blocker: No test ran after the last edit (seq 5' in capsys.readouterr().out
    assert evidence_cli(['validate', str(CHECK_SAMPLES / 'violation-tests-after-last-edit.json')]) == 0
    capsys.readouterr()
    assert evidence_cli(['validate', '--checks', '--format', 'json', str(CHECK_SAMPLES / 'violation-trace.json'),
                         str(SAMPLES / 'invalid-schema.json')]) == 1
    results = json.loads(capsys.readouterr().out)['results']
    assert [c['status'] for c in results[0]['checks']] == ['fail', 'pass', 'pass']
    assert 'checks' not in results[1]  # invalid packs are reported, not judged


def test_agent_tracer_evidence_validate_checks(capsys):
    assert cli.main(['evidence', 'validate', '--checks', str(CHECK_SAMPLES / 'violation-test-tamper.json')]) == 1
    assert 'TEST-TAMPER: fail' in capsys.readouterr().out


# --- docs -----------------------------------------------------------------------------------------------------------

def test_docs_cover_every_check_and_are_linked():
    text = DOC.read_text(encoding='utf-8')
    for check_id in CHECK_IDS:
        assert f'`{check_id}`' in text
    assert 'EVIDENCE_CHECKS.md' in (ROOT / 'docs' / 'evidence-pack.md').read_text(encoding='utf-8')
