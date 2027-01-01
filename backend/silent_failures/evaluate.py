"""Score agent-tracer's detectors on the labelled silent-failure set, deterministically.

Each detector under test is run on every labelled run. A detector *claims* one failure mode (or
none, for efficiency and error detectors that were not built for silent failures). A run is
predicted as a mode when any detector claiming that mode fires on it. Then, per mode:

    precision = runs correctly predicted / runs predicted as the mode
    recall    = runs correctly predicted / runs labelled with the mode

``localized`` counts true positives whose finding points at an event in the label's
``evidence_seqs``. No model, network or clock is used, so the same detectors and set always give
the same report.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Callable

from ..advisor.decompose import decompose
from ..advisor.detectors import AdvisorConfig, detect_session
from ..advisor.model import build_trace
from ..diagnosis import diagnose
from .dataset import DATASET_NAME, FAILURE_MODES, MODES, summarize

ENGINE = 'silent-failure-eval-v1'


@dataclass(frozen=True)
class Detector:
    """A named check over one run. ``claims`` is the failure mode it is meant to find, or None."""
    name: str
    claims: str | None
    findings: Callable[[dict], list[dict]]  # run -> [{'seqs': [...]}, ...]; empty when it does not fire


def _advisor_findings(run: dict, config: AdvisorConfig) -> dict[str, list[dict]]:
    trace = build_trace(run['id'], run['events'], status=run.get('status', 'unknown'), metadata=run.get('metadata'))
    out = defaultdict(list)
    for f in detect_session(trace, decompose(trace), config):
        out[f['detector']].append({'seqs': f['seqs'], 'detail': f['detail']})
    return out


def _diagnosis_findings(run: dict) -> dict[str, list[dict]]:
    out = defaultdict(list)
    for h in diagnose(run['events'], status=run.get('status', 'unknown'))['hypotheses']:
        # Hypothesis ids carry the seq they were found at (repeated_call_12); the family is the rule.
        family = h['id'].rstrip('0123456789').rstrip('_')
        out[family].append({'seqs': h['evidence_seqs'], 'detail': h['observation']})
    return out


# Which existing rule claims which silent-failure mode. Rules not listed here are reported as
# "unmapped": they still run, and their firing on clean runs is shown, but they predict nothing.
ADVISOR_CLAIMS = {
    'duplicate_fetch': 'no_progress_loop',
    'failure_loop': 'no_progress_loop',
    'large_low_use_result': 'ignored_tool_result',
    'chatty_tool': None, 'serial_independent_calls': None, 'protocol_overhead': None,
    'cache_prefix_unstable': None, 'context_dominance': None,
}
DIAGNOSIS_CLAIMS = {
    'repeated_call': 'no_progress_loop',
    'unattributed_result': 'ignored_tool_result',
    'instruction_removed': 'instruction_dropped',
    'timeout': None, 'execution_error': None,
}


def default_detectors(config: AdvisorConfig | None = None) -> list[Detector]:
    """Every per-session detector in agent-tracer today, with the mode each one claims."""
    config = config or AdvisorConfig()
    cache: dict[tuple, dict] = {}

    def cached(source: str, run: dict) -> dict:
        key = (source, run['id'])
        if key not in cache:
            cache[key] = _advisor_findings(run, config) if source == 'advisor' else _diagnosis_findings(run)
        return cache[key]

    detectors = [Detector(f'advisor.{name}', claims, lambda run, n=name: cached('advisor', run).get(n, []))
                 for name, claims in ADVISOR_CLAIMS.items()]
    detectors += [Detector(f'diagnosis.{name}', claims, lambda run, n=name: cached('diagnosis', run).get(n, []))
                  for name, claims in DIAGNOSIS_CLAIMS.items()]
    return detectors


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def evaluate(runs: list[dict], detectors: list[Detector] | None = None) -> dict:
    """Score detectors on labelled runs. Pass extra detectors (e.g. TRC-16's) to compare them."""
    detectors = detectors if detectors is not None else default_detectors()
    unknown = sorted({d.claims for d in detectors if d.claims is not None and d.claims not in FAILURE_MODES})
    if unknown:
        raise ValueError(f'detectors claim unknown failure modes: {unknown}')
    labels = {r['id']: r['label']['failure_mode'] for r in runs}
    evidence = {r['id']: set(r['label']['evidence_seqs']) for r in runs}
    fired: dict[str, dict[str, list[dict]]] = {}
    for d in detectors:
        fired[d.name] = {}
        for r in runs:
            found = d.findings(r)
            if found:
                fired[d.name][r['id']] = found

    def localized(found: list[dict], rid: str) -> bool:
        return any(set(f.get('seqs') or []) & evidence[rid] for f in found)

    detector_rows, unmapped = [], []
    for d in detectors:
        hits = fired[d.name]
        if d.claims is None:
            unmapped.append({'detector': d.name, 'fired_runs': len(hits),
                             'fired_on_silent': sum(1 for rid in hits if labels[rid] != 'none'),
                             'fired_on_clean': sum(1 for rid in hits if labels[rid] == 'none')})
            continue
        tp = sorted(rid for rid in hits if labels[rid] == d.claims)
        fp = sorted(rid for rid in hits if labels[rid] != d.claims)
        positives = sum(1 for m in labels.values() if m == d.claims)
        detector_rows.append({'detector': d.name, 'claims': d.claims, 'fired_runs': len(hits), 'tp': len(tp),
                              'fp': len(fp), 'fn': positives - len(tp), 'precision': _ratio(len(tp), len(hits)),
                              'recall': _ratio(len(tp), positives),
                              'localized': sum(1 for rid in tp if localized(hits[rid], rid)),
                              'false_positive_runs': fp})

    predicted: dict[str, set[str]] = defaultdict(set)
    finding_by_run_mode: dict[tuple, list[dict]] = defaultdict(list)
    for d in detectors:
        if d.claims is None:
            continue
        for rid, found in fired[d.name].items():
            predicted[rid].add(d.claims)
            finding_by_run_mode[(rid, d.claims)].extend(found)

    mode_rows = []
    for mode in FAILURE_MODES:
        claimants = [d.name for d in detectors if d.claims == mode]
        labelled = {rid for rid, m in labels.items() if m == mode}
        hits = {rid for rid in labels if mode in predicted[rid]}
        tp = labelled & hits
        mode_rows.append({'mode': mode, 'runs': len(labelled), 'detectors': claimants, 'predicted': len(hits),
                          'tp': len(tp), 'fp': len(hits - labelled), 'fn': len(labelled - hits),
                          'precision': _ratio(len(tp), len(hits)), 'recall': _ratio(len(tp), len(labelled)),
                          'localized': sum(1 for rid in tp if localized(finding_by_run_mode[(rid, mode)], rid)),
                          'missed_runs': sorted(labelled - hits), 'false_positive_runs': sorted(hits - labelled)})

    silent = {rid for rid, m in labels.items() if m != 'none'}
    flagged = {rid for rid in labels if predicted[rid]}
    lookalike_rows = defaultdict(lambda: {'runs': 0, 'flagged': 0})
    for r in runs:
        look = r['label'].get('lookalike')
        if look:
            lookalike_rows[look]['runs'] += 1
            lookalike_rows[look]['flagged'] += 1 if predicted[r['id']] else 0
    overall = {'silent_runs': len(silent), 'clean_runs': len(labels) - len(silent),
               'flagged_silent': len(flagged & silent), 'flagged_clean': len(flagged - silent),
               'precision': _ratio(len(flagged & silent), len(flagged)), 'recall': _ratio(len(flagged & silent), len(silent)),
               'mode_correct': sum(1 for rid in silent if labels[rid] in predicted[rid])}
    return {
        'engine': ENGINE, 'dataset': dict(summarize(runs), name=DATASET_NAME),
        'overall': overall, 'modes': mode_rows, 'detectors': detector_rows, 'unmapped_detectors': unmapped,
        'lookalikes': {m: dict(v) for m, v in sorted(lookalike_rows.items())},
        'uncovered_modes': [row['mode'] for row in mode_rows if not row['detectors']],
        'limitations': [
            'The runs are synthetic and labelled by their generator; two-person review is still to do.',
            'Scores are per run, not per event; "localized" is the only check that a finding points at the evidence.',
            'Six runs per failure mode: one run moves a mode\'s recall by about 0.17. Read the numbers as a baseline, not a benchmark.',
            'Detectors that were not built for silent failures are mapped to the closest mode; a low score is not a bug in them.',
        ],
    }


def _fmt(x) -> str:
    return '-' if x is None else f'{x:.2f}'


def to_markdown(report: dict) -> str:
    ds, ov = report['dataset'], report['overall']
    lines = [f'## Silent-failure baseline ({ds["name"]}, {ds["runs"]} runs)', '',
             f'Any mapped detector flags {ov["flagged_silent"]} of {ov["silent_runs"]} silent failures '
             f'(recall {_fmt(ov["recall"])}) and {ov["flagged_clean"]} of {ov["clean_runs"]} clean runs '
             f'(precision {_fmt(ov["precision"])}); the predicted mode is right for {ov["mode_correct"]}.', '',
             '| Failure mode | Runs | Detectors | Precision | Recall | Localized |', '|---|---|---|---|---|---|']
    for row in report['modes']:
        names = ', '.join(f'`{n}`' for n in row['detectors']) or 'none yet'
        lines.append(f'| `{row["mode"]}` | {row["runs"]} | {names} | {_fmt(row["precision"])} | '
                     f'{_fmt(row["recall"])} | {row["localized"]}/{row["tp"]} |')
    lines += ['', '| Detector | Claims | Fired | TP | FP | FN | Precision | Recall |', '|---|---|---|---|---|---|---|---|']
    for row in report['detectors']:
        lines.append(f'| `{row["detector"]}` | `{row["claims"]}` | {row["fired_runs"]} | {row["tp"]} | {row["fp"]} | '
                     f'{row["fn"]} | {_fmt(row["precision"])} | {_fmt(row["recall"])} |')
    noisy = [u for u in report['unmapped_detectors'] if u['fired_runs']]
    if noisy:
        lines += ['', 'Unmapped detectors that fired: ' + ', '.join(
            f'`{u["detector"]}` ({u["fired_runs"]} run{"" if u["fired_runs"] == 1 else "s"}, {u["fired_on_clean"]} clean)' for u in noisy) + '.']
    if report['uncovered_modes']:
        lines += ['', 'No detector yet for: ' + ', '.join(f'`{m}`' for m in report['uncovered_modes']) + '.']
    return '\n'.join(lines) + '\n'


__all__ = ['ADVISOR_CLAIMS', 'DIAGNOSIS_CLAIMS', 'Detector', 'ENGINE', 'MODES', 'default_detectors', 'evaluate', 'to_markdown']
