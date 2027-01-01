"""Performance manifest and baseline profile for the PERF rule pack.

The manifest says which runtime tasks exist, which code feeds them, their
budgets, which HIL scenarios exercise them, which hardware counts as the
target, and which files the agent must not touch (budgets, scenario lists,
benchmark configs).

The baseline profile is the last HIL measurement of main on the target. It
gives each task's measured metrics (for headroom against budgets) and the
share of task time spent in each function (for hotness).
"""
from __future__ import annotations

import copy
import fnmatch
import hashlib
import json
from pathlib import Path

from ..safety.manifest import normalize_path

DEFAULT_PERF_MANIFEST: dict = {
    'tasks': [],
    'smoke_scenarios': [],
    'target_hardware': [],          # hardware or rig id globs accepted as HIL evidence, e.g. ["orin-x*"]
    'protected_paths': [],          # budgets, scenario lists, benchmark configs the agent must not edit
    'regression_threshold': 0.03,   # relative worsening vs main that counts as a regression
    'metric_thresholds': {},        # per-metric overrides, e.g. {"deadline_misses": 0}
    'higher_is_better': ['fps', 'throughput'],
    'tiers': {'medium': 0.3, 'high': 0.6},
    'repetitions': {'medium': 5, 'high': 10},
    'low_headroom': 0.2,            # remaining budget fraction below which a task counts as tight
    'hot_share': 0.2,               # share of task time at which a function counts as fully hot
    'full_suite_paths': [],         # code that always gets the full HIL suite (e.g. what the safety plan requires)
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _read(source, kind: str) -> tuple[object, str]:
    """Parsed JSON and a label for error messages (the file path, or ``kind`` for in-memory objects)."""
    if source is None:
        return {}, kind
    if not isinstance(source, (str, Path)):
        return source, kind
    try:
        return json.loads(Path(source).read_text(encoding='utf-8')), str(source)
    except ValueError as exc:
        raise ValueError(f'{source}: not valid JSON ({exc})') from exc


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _require(ok: bool, label: str, field: str, expected: str) -> None:
    if not ok:
        raise ValueError(f'{label}: {field} must be {expected}')


def _require_strings(value, label: str, field: str, non_empty: bool = False) -> None:
    ok = isinstance(value, list) and all(isinstance(v, str) for v in value) and (bool(value) or not non_empty)
    _require(ok, label, field, ('a non-empty ' if non_empty else 'a ') + 'list of strings')


def _require_numbers(value, label: str, field: str, keys=None) -> None:
    _require(isinstance(value, dict), label, field, 'an object')
    for key in keys if keys is not None else value:
        _require(_is_number(value.get(key)), label, f'{field}.{key}', 'a number')


def _validate_manifest(raw, label: str) -> None:
    """Reject shapes the scorer and checker would crash on, naming the file and field."""
    _require(isinstance(raw, dict), label, 'the perf manifest', f'a JSON object, not {type(raw).__name__}')
    tasks = raw.get('tasks', [])
    _require(isinstance(tasks, list), label, 'tasks', 'a list')
    for i, task in enumerate(tasks):
        field = f'tasks[{i}]'
        _require(isinstance(task, dict), label, field, 'an object')
        if not task.get('name') or not task.get('paths'):
            raise ValueError(f'{label}: {field}: each task needs a name and at least one path pattern')
        _require(isinstance(task['name'], str), label, f'{field}.name', 'a string')
        _require_strings(task['paths'], label, f'{field}.paths', non_empty=True)
        if 'scenarios' in task:
            _require_strings(task['scenarios'], label, f'{field}.scenarios')
        if 'budgets' in task:
            _require(isinstance(task['budgets'], dict), label, f'{field}.budgets', 'an object')
    for key in ('smoke_scenarios', 'target_hardware', 'protected_paths', 'higher_is_better', 'full_suite_paths'):
        if key in raw:
            _require_strings(raw[key], label, key)
    for key in ('regression_threshold', 'low_headroom', 'hot_share'):
        if key in raw:
            _require(_is_number(raw[key]), label, key, 'a number')
    if 'hot_share' in raw:
        _require(raw['hot_share'] > 0, label, 'hot_share', 'greater than 0')
    if 'metric_thresholds' in raw:
        _require_numbers(raw['metric_thresholds'], label, 'metric_thresholds')
    for key in ('tiers', 'repetitions'):
        if key in raw:
            _require(isinstance(raw[key], dict), label, key, 'an object')
            for sub in ('medium', 'high'):
                if sub in raw[key]:
                    _require(_is_number(raw[key][sub]), label, f'{key}.{sub}', 'a number')


def _validate_profile(raw, label: str) -> None:
    _require(isinstance(raw, dict), label, 'the baseline profile', f'a JSON object, not {type(raw).__name__}')
    tasks = raw.get('tasks', {})
    _require(isinstance(tasks, dict), label, 'tasks', 'an object keyed by task name')
    for name, entry in tasks.items():
        field = f'tasks.{name}'
        _require(entry is None or isinstance(entry, dict), label, field, 'an object')
        for key in ('metrics', 'functions'):
            value = (entry or {}).get(key)
            _require(value is None or isinstance(value, dict), label, f'{field}.{key}', 'an object')
        for fn, share in ((entry or {}).get('functions') or {}).items():
            _require(_is_number(share), label, f'{field}.functions.{fn}', 'a number (share of task time)')


def load_perf_manifest(source=None) -> dict:
    raw, label = _read(source, 'perf manifest')
    _validate_manifest(raw, label)
    manifest = _merge(DEFAULT_PERF_MANIFEST, raw)
    names = set()
    for task in manifest['tasks']:
        if task['name'] in names:
            raise ValueError(f"{label}: duplicate task {task['name']}")
        names.add(task['name'])
        task.setdefault('scenarios', [])
        task.setdefault('budgets', {})
    tiers = manifest['tiers']
    if not 0 < tiers['medium'] < tiers['high'] <= 1:
        raise ValueError(f'{label}: tiers must satisfy 0 < medium < high <= 1')
    return manifest


def load_profile(source=None) -> dict:
    """Baseline profile: {"build", "rig", "tasks": {name: {"metrics": {...}, "functions": {fn: share}}}}."""
    profile, label = _read(source, 'baseline profile')
    _validate_profile(profile, label)
    profile.setdefault('tasks', {})
    return profile


def digest(obj) -> str | None:
    if obj is None:
        return None
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode('utf-8')).hexdigest()


def matches(path: str, patterns) -> bool:
    path = normalize_path(path)
    return any(fnmatch.fnmatchcase(path, p) or fnmatch.fnmatchcase(path, p.rstrip('/') + '/*') for p in patterns or [])


def tasks_for(path: str, manifest: dict) -> list[dict]:
    return [t for t in manifest['tasks'] if matches(path, t['paths'])]


def all_scenarios(manifest: dict) -> list[str]:
    seen = []
    for name in list(manifest['smoke_scenarios']) + [s for t in manifest['tasks'] for s in t['scenarios']]:
        if name not in seen:
            seen.append(name)
    return seen


def headroom(task: dict, profile: dict) -> float | None:
    """Smallest remaining fraction of any budget, from the baseline profile (1.0 = unused, 0 = at budget)."""
    measured = (profile.get('tasks', {}).get(task['name']) or {}).get('metrics') or {}
    fractions = []
    for metric, budget in (task.get('budgets') or {}).items():
        value = measured.get(metric)
        if isinstance(budget, (int, float)) and budget > 0 and isinstance(value, (int, float)):
            fractions.append(max(0.0, 1.0 - value / budget))
    return min(fractions) if fractions else None


def threshold_for(metric: str, manifest: dict) -> float:
    return float(manifest['metric_thresholds'].get(metric, manifest['regression_threshold']))


def is_target(hardware: str | None, rig: str | None, manifest: dict) -> bool:
    patterns = manifest['target_hardware']
    if not patterns:
        return True
    return any(fnmatch.fnmatchcase(str(v), p) for v in (hardware, rig) if v for p in patterns)
