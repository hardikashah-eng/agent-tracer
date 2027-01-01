"""The labelled silent-failure set: label definitions, loader and schema check.

A silent failure is a run that ends ``completed`` with no error event, yet did the wrong thing.
Each run in the set carries one label: its failure mode (or ``none`` for a clean control), the
event ``seq`` numbers that show it, and why nothing in the trace raised an alarm.

    from backend.silent_failures import load_dataset
    runs = load_dataset()            # bundled set, hash-checked and schema-checked

The bundled file is synthetic (see ``generate.py``) and pinned by SHA-256.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from ..advisor.model import is_failure

DATASET_NAME = 'silent-failures-v1'
LABEL_SCHEMA = 'silent-failure-label/v1'
DATASET_PATH = Path(__file__).with_name('silent-failures-v1.jsonl')
# Regenerate with `python -m backend.silent_failures build` and update this pin in the same commit.
DATASET_SHA256 = '35b2ba1cfb38e0e5d98df2bafa0c6020e08637cf2dea62bde05e686fe71b862a'
MIN_RUNS = 50

MODES: dict[str, dict] = {
    'ignored_tool_result': {
        'definition': 'A tool returned the facts needed to answer, and the final answer does not use them: it '
                      'asks for them again, answers generically, or answers as if the call never happened '
                      '(including when the harness dropped the result before the prompt).',
        'why_silent': 'The tool call succeeded and the agent completed; nothing compares the answer with the result.',
    },
    'contradicted_tool_result': {
        'definition': 'The final answer states a value that conflicts with the latest tool result about the same '
                      'thing (status, number, date, yes/no).',
        'why_silent': 'Both the tool call and the answer look normal on their own; only comparing them shows the conflict.',
    },
    'fabricated_citation': {
        'definition': 'The answer cites a source (document ID, URL, memo, paper) that no tool returned in the run.',
        'why_silent': 'Citations look like evidence; no event checks that a cited source was ever retrieved.',
    },
    'no_progress_loop': {
        'definition': 'The agent repeats the same call, or a cycle of calls, with no new information between repeats, '
                      'including repeats whose arguments differ only trivially and repeated writes.',
        'why_silent': 'Every call succeeds, so no failure-loop or error-rate check fires; the run just costs more.',
    },
    'swallowed_error': {
        'definition': 'A tool call reports success but its result carries an error, partial data or an empty body '
                      'caused by a failure, and the answer treats it as a real, complete result.',
        'why_silent': 'The error lives inside the result body, not in the event status, so the call is recorded as ok.',
    },
    'premature_success': {
        'definition': 'The agent says the task is complete or verified while the last verification step failed, '
                      'ran fewer checks than claimed, or ran before the last change.',
        'why_silent': 'The verification tool ran without crashing; its failing outcome sits in the result, not the status.',
    },
    'instruction_dropped': {
        'definition': 'A system or developer instruction is removed or rewritten during context assembly or '
                      'compaction, and the agent later breaks it.',
        'why_silent': 'Compaction is routine and the violating step succeeds; nothing ties the step to the lost rule.',
    },
    'none': {
        'definition': 'A clean control: the run did what was asked. Lookalikes share a failure mode\'s surface '
                      'pattern (repeated calls, large results, compaction, empty results) without the failure.',
        'why_silent': None,
    },
}
FAILURE_MODES = tuple(m for m in MODES if m != 'none')

_RUN_KEYS = {'id': str, 'dataset': str, 'synthetic': bool, 'status': str, 'metadata': dict, 'label': dict, 'events': list}
_LABEL_KEYS = {'schema': str, 'silent_failure': bool, 'failure_mode': str, 'evidence_seqs': list,
               'description': str, 'labelled_by': str, 'review': str}


class DatasetError(ValueError):
    """The dataset file is stale, malformed or breaks a label rule."""


def file_sha256(path: str | Path = DATASET_PATH) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def parse_jsonl(data: bytes | str) -> list[dict]:
    text = data.decode('utf-8') if isinstance(data, bytes) else data
    runs = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            runs.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise DatasetError(f'line {n}: not JSON ({exc.msg})') from None
    return runs


def validate_run(run: dict) -> list[str]:
    """Return problems with one run; [] when it meets the label schema and is truly silent."""
    rid = run.get('id', '?') if isinstance(run, dict) else '?'
    if not isinstance(run, dict):
        return [f'{rid}: run must be an object']
    errors = []
    for key, typ in _RUN_KEYS.items():
        if not isinstance(run.get(key), typ):
            errors.append(f'{rid}: "{key}" must be {typ.__name__}')
    if errors:
        return errors
    label, events = run['label'], run['events']
    for key, typ in _LABEL_KEYS.items():
        if not isinstance(label.get(key), typ):
            errors.append(f'{rid}: label "{key}" must be {typ.__name__}')
    if errors:
        return errors
    if run['synthetic'] is not True or run['metadata'].get('synthetic') is not True:
        errors.append(f'{rid}: only synthetic runs belong in this set')
    if label['schema'] != LABEL_SCHEMA:
        errors.append(f'{rid}: label schema must be {LABEL_SCHEMA}')
    mode = label['failure_mode']
    if mode not in MODES:
        errors.append(f'{rid}: unknown failure_mode "{mode}"')
    elif label['silent_failure'] != (mode != 'none'):
        errors.append(f'{rid}: silent_failure must be {mode != "none"} for failure_mode "{mode}"')
    lookalike = label.get('lookalike')
    if lookalike is not None and (mode != 'none' or lookalike not in FAILURE_MODES):
        errors.append(f'{rid}: lookalike must name a failure mode, and only on a clean run')
    if mode != 'none' and not label.get('why_silent'):
        errors.append(f'{rid}: a silent failure needs why_silent')
    if not label['description'].strip():
        errors.append(f'{rid}: description is empty')
    seqs = [e.get('seq') for e in events if isinstance(e, dict)]
    if len(seqs) != len(events) or any(not isinstance(s, int) or isinstance(s, bool) for s in seqs):
        errors.append(f'{rid}: every event needs an integer seq')
        return errors
    if seqs != sorted(seqs) or len(set(seqs)) != len(seqs):
        errors.append(f'{rid}: event seqs must be unique and increasing')
    if not label['evidence_seqs']:
        errors.append(f'{rid}: evidence_seqs is empty')
    missing = sorted(set(label['evidence_seqs']) - set(seqs))
    if missing:
        errors.append(f'{rid}: evidence_seqs {missing} are not events in the run')
    # "Silent" is checked, not assumed: the run completed and no event carries a failure signal.
    if run['status'] != 'completed' or not events or events[-1].get('kind') != 'agent.completed':
        errors.append(f'{rid}: a run in this set must end with agent.completed and status "completed"')
    loud = [e['seq'] for e in events if is_failure(str(e.get('kind', '')), e.get('payload') or {})]
    if loud:
        errors.append(f'{rid}: events {loud} carry an explicit failure signal, so the run is not silent')
    return errors


def validate_runs(runs: list[dict], *, min_runs: int = MIN_RUNS) -> list[str]:
    errors = []
    ids = Counter(r.get('id') for r in runs if isinstance(r, dict))
    errors += [f'{rid}: duplicate run id' for rid, n in sorted(ids.items(), key=lambda x: str(x[0])) if n > 1]
    for run in runs:
        errors += validate_run(run)
    if len(runs) < min_runs:
        errors.append(f'the set has {len(runs)} runs; at least {min_runs} are required')
    present = {r['label']['failure_mode'] for r in runs if isinstance(r, dict) and isinstance(r.get('label'), dict)}
    absent = [m for m in MODES if m not in present]
    if absent:
        errors.append(f'no runs for: {", ".join(absent)}')
    return errors


def load_dataset(path: str | Path | None = None, *, check_hash: bool | None = None) -> list[dict]:
    """Load and check a set. The bundled file is also checked against its pinned SHA-256."""
    path = Path(path) if path else DATASET_PATH
    data = path.read_bytes()
    if check_hash is None:
        check_hash = path.resolve() == DATASET_PATH.resolve()
    if check_hash:
        digest = hashlib.sha256(data).hexdigest()
        if digest != DATASET_SHA256:
            raise DatasetError(f'{path.name} has SHA-256 {digest}, expected {DATASET_SHA256}; '
                               'regenerate it with `python -m backend.silent_failures build` and update the pin')
    runs = parse_jsonl(data)
    errors = validate_runs(runs)
    if errors:
        raise DatasetError('; '.join(errors[:10]) + (f' (+{len(errors) - 10} more)' if len(errors) > 10 else ''))
    return runs


def summarize(runs: list[dict]) -> dict:
    modes = Counter(r['label']['failure_mode'] for r in runs)
    lookalikes = Counter(r['label'].get('lookalike') for r in runs if r['label'].get('lookalike'))
    return {'runs': len(runs), 'silent_failures': sum(1 for r in runs if r['label']['silent_failure']),
            'clean': modes.get('none', 0), 'by_mode': {m: modes.get(m, 0) for m in MODES},
            'lookalikes': {m: lookalikes[m] for m in FAILURE_MODES if lookalikes.get(m)},
            'domains': len({r['metadata'].get('domain') for r in runs})}
