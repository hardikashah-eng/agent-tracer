"""TRC-15: labelled silent-failure set, its schema check, and the detector evaluation harness."""
import copy
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import pytest

from backend.silent_failures import (
    DATASET_PATH,
    DATASET_SHA256,
    FAILURE_MODES,
    MODES,
    DatasetError,
    Detector,
    default_detectors,
    evaluate,
    load_dataset,
    to_markdown,
    validate_run,
    validate_runs,
)
from backend.silent_failures.__main__ import main
from backend.silent_failures.generate import build_runs, dumps

ROOT = Path(__file__).resolve().parents[1]
# Second pin, independent of the module constant, so a silent edit to both is still caught in review.
PINNED_SHA256 = '35b2ba1cfb38e0e5d98df2bafa0c6020e08637cf2dea62bde05e686fe71b862a'


@pytest.fixture(scope='module')
def runs():
    return load_dataset()


@pytest.fixture(scope='module')
def report(runs):
    return evaluate(runs)


def _run(runs, rid):
    return copy.deepcopy(next(r for r in runs if r['id'] == rid))


def test_bundled_file_is_pinned_and_reproducible():
    data = DATASET_PATH.read_bytes()
    assert hashlib.sha256(data).hexdigest() == DATASET_SHA256 == PINNED_SHA256
    assert dumps(build_runs()) == data, 'run `python -m backend.silent_failures build` and update both pins'
    assert dumps(build_runs()) == dumps(build_runs())


def test_set_size_and_balance(runs):
    assert len(runs) >= 50
    modes = Counter(r['label']['failure_mode'] for r in runs)
    assert all(modes[m] >= 5 for m in FAILURE_MODES)
    assert modes['none'] >= 10
    lookalikes = {r['label']['lookalike'] for r in runs if r['label'].get('lookalike')}
    assert lookalikes == set(FAILURE_MODES), 'every failure mode needs at least one clean lookalike'
    assert len({r['id'] for r in runs}) == len(runs)


def test_every_run_is_labelled_synthetic_and_silent(runs):
    assert validate_runs(runs) == []
    for r in runs:
        label = r['label']
        assert r['synthetic'] is True and r['metadata']['synthetic'] is True
        assert label['failure_mode'] in MODES and label['description']
        assert (label['why_silent'] is not None) == label['silent_failure']
        assert r['status'] == 'completed' and r['events'][-1]['kind'] == 'agent.completed'
        assert all(not e['kind'].endswith(('.error', '.failed')) for e in r['events'])


def test_no_real_looking_hosts_or_addresses():
    text = DATASET_PATH.read_text(encoding='utf-8')
    hosts = set(re.findall(r'https?://([A-Za-z0-9.-]+)', text))
    emails = set(re.findall(r'[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]+)', text))
    assert hosts and all(h.endswith(('example.com', 'example.org')) for h in hosts), hosts
    assert all(d.endswith(('example.com', 'example.org')) for d in emails), emails


def test_evidence_seqs_point_at_events(runs):
    for r in runs:
        seqs = {e['seq'] for e in r['events']}
        assert set(r['label']['evidence_seqs']) <= seqs, r['id']


@pytest.mark.parametrize('mutate, message', [
    (lambda r: r['events'][-2]['payload'].update(success=False), 'not silent'),
    (lambda r: r['events'].__setitem__(-1, dict(r['events'][-1], kind='agent.failed')), 'agent.completed'),
    (lambda r: r['label'].update(evidence_seqs=[999]), 'not events in the run'),
    (lambda r: r['label'].update(failure_mode='hallucination'), 'unknown failure_mode'),
    (lambda r: r['label'].update(silent_failure=False), 'silent_failure must be True'),
    (lambda r: r['label'].update(lookalike='swallowed_error'), 'lookalike'),
    (lambda r: r['label'].update(why_silent=None), 'why_silent'),
    (lambda r: r.update(synthetic=False), 'synthetic'),
    (lambda r: r['label'].pop('evidence_seqs'), 'evidence_seqs'),
    (lambda r: r['events'].reverse(), 'increasing'),
])
def test_validate_run_rejects_bad_labels(runs, mutate, message):
    run = _run(runs, 'sf-contradicted-01')
    assert validate_run(run) == []
    mutate(run)
    errors = validate_run(run)
    assert errors and any(message in e for e in errors), errors


def test_validate_runs_counts_and_duplicates(runs):
    few = [_run(runs, 'sf-loop-01'), _run(runs, 'sf-loop-01')]
    errors = validate_runs(few)
    assert any('duplicate run id' in e for e in errors)
    assert any('at least 50' in e for e in errors)
    assert any('no runs for' in e for e in errors)


def test_load_dataset_refuses_a_drifted_bundled_file(tmp_path, monkeypatch, runs):
    copy_path = tmp_path / 'silent-failures-v1.jsonl'
    copy_path.write_bytes(DATASET_PATH.read_bytes().replace(b'cancelled', b'canceled', 1))
    # An explicit other path is schema-checked but not hash-checked...
    assert len(load_dataset(copy_path)) == len(runs)
    # ...unless asked, and then the drift is named.
    with pytest.raises(DatasetError, match='expected'):
        load_dataset(copy_path, check_hash=True)
    bad = tmp_path / 'bad.jsonl'
    bad.write_text('{"id": 1}\nnot json\n')
    with pytest.raises(DatasetError, match='line 2'):
        load_dataset(bad)


def test_evaluation_is_deterministic(runs, report):
    again = evaluate(copy.deepcopy(runs))
    assert json.dumps(report, sort_keys=True) == json.dumps(again, sort_keys=True)


def test_report_arithmetic_is_consistent(runs, report):
    labels = Counter(r['label']['failure_mode'] for r in runs)
    for row in report['modes']:
        assert row['tp'] + row['fn'] == row['runs'] == labels[row['mode']]
        assert row['tp'] + row['fp'] == row['predicted']
        assert row['localized'] <= row['tp']
        if row['predicted']:
            assert row['precision'] == round(row['tp'] / row['predicted'], 3)
        else:
            assert row['precision'] is None
    for row in report['detectors']:
        assert row['tp'] + row['fp'] == row['fired_runs']
        assert row['tp'] + row['fn'] == labels[row['claims']]
    ov = report['overall']
    assert ov['silent_runs'] + ov['clean_runs'] == len(runs)
    assert report['uncovered_modes'] == [r['mode'] for r in report['modes'] if not r['detectors']]


def test_an_oracle_scores_perfectly_and_a_firehose_does_not(runs):
    def oracle(mode):
        return lambda run: [{'seqs': run['label']['evidence_seqs']}] if run['label']['failure_mode'] == mode else []
    perfect = evaluate(runs, [Detector(f'oracle.{m}', m, oracle(m)) for m in FAILURE_MODES])
    assert all(r['precision'] == 1.0 and r['recall'] == 1.0 and r['localized'] == r['runs'] for r in perfect['modes'])
    assert perfect['overall']['flagged_clean'] == 0 and perfect['uncovered_modes'] == []

    firehose = evaluate(runs, [Detector('always', 'swallowed_error', lambda run: [{'seqs': []}])])
    row = next(r for r in firehose['modes'] if r['mode'] == 'swallowed_error')
    assert row['recall'] == 1.0 and row['precision'] == round(6 / len(runs), 3) and row['localized'] == 0


def test_unknown_claim_is_refused(runs):
    with pytest.raises(ValueError, match='unknown failure modes'):
        evaluate(runs, [Detector('x', 'not_a_mode', lambda run: [])])


def test_default_detectors_cover_every_per_session_rule():
    names = {d.name for d in default_detectors()}
    assert {'advisor.duplicate_fetch', 'advisor.large_low_use_result', 'diagnosis.repeated_call',
            'diagnosis.instruction_removed', 'diagnosis.unattributed_result'} <= names


def test_lookalikes_are_scored_as_clean(report):
    assert set(report['lookalikes']) == set(FAILURE_MODES)
    assert all(v['flagged'] <= v['runs'] for v in report['lookalikes'].values())


def test_docs_baseline_matches_the_harness(report):
    doc = (ROOT / 'docs' / 'SILENT_FAILURES.md').read_text(encoding='utf-8')
    block = doc.split('<!-- baseline:start -->\n', 1)[1].split('<!-- baseline:end -->', 1)[0]
    assert block == to_markdown(report), 'regenerate with `python -m backend.silent_failures evaluate --markdown`'
    for mode in FAILURE_MODES:
        assert f'`{mode}`' in doc


def test_cli(capsys, tmp_path):
    assert main(['validate']) == 0
    assert 'ok: 56 runs' in capsys.readouterr().out
    assert main(['evaluate', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['engine'] == 'silent-failure-eval-v1'
    assert main(['evaluate']) == 0
    assert 'no_progress_loop' in capsys.readouterr().out
    assert main(['build', '--check']) == 0
    out = tmp_path / 'set.jsonl'
    assert main(['build', '-o', str(out)]) == 0
    assert out.read_bytes() == DATASET_PATH.read_bytes()
    out.write_text('stale\n')
    assert main(['build', '--check', '-o', str(out)]) == 1
    assert main(['validate', '--dataset', str(out)]) == 1
