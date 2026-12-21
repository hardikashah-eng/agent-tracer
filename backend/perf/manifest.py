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


def _read(source):
    if source is None:
        return {}
    if isinstance(source, dict):
        return source
    return json.loads(Path(source).read_text(encoding='utf-8'))


def load_perf_manifest(source=None) -> dict:
    manifest = _merge(DEFAULT_PERF_MANIFEST, _read(source))
    names = set()
    for task in manifest['tasks']:
        if not task.get('name') or not task.get('paths'):
            raise ValueError('Each task needs a name and at least one path pattern')
        if task['name'] in names:
            raise ValueError(f"Duplicate task {task['name']}")
        names.add(task['name'])
        task.setdefault('scenarios', [])
        task.setdefault('budgets', {})
    tiers = manifest['tiers']
    if not 0 < tiers['medium'] < tiers['high'] <= 1:
        raise ValueError('tiers must satisfy 0 < medium < high <= 1')
    return manifest


def load_profile(source=None) -> dict:
    """Baseline profile: {"build", "rig", "tasks": {name: {"metrics": {...}, "functions": {fn: share}}}}."""
    profile = _read(source)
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


def headroom(task: dict, profile: dict, higher_is_better=()) -> float | None:
    """Smallest remaining fraction of any budget, from the baseline profile (1.0 = unused, 0 = at budget).

    A budget is a ceiling for most metrics (latency, memory): headroom is the share of the
    budget not yet used, ``1 - value / budget``. For metrics in ``higher_is_better`` (fps,
    throughput) the budget is a floor: headroom is the share of the measured value that can
    be lost before the floor is reached, ``1 - budget / value``.
    """
    measured = (profile.get('tasks', {}).get(task['name']) or {}).get('metrics') or {}
    floors = set(higher_is_better or ())
    fractions = []
    for metric, budget in (task.get('budgets') or {}).items():
        value = measured.get(metric)
        if not (isinstance(budget, (int, float)) and budget > 0 and isinstance(value, (int, float))):
            continue
        if metric in floors:
            fractions.append(max(0.0, 1.0 - budget / value) if value > 0 else 0.0)
        else:
            fractions.append(max(0.0, 1.0 - value / budget))
    return min(fractions) if fractions else None


def threshold_for(metric: str, manifest: dict) -> float:
    return float(manifest['metric_thresholds'].get(metric, manifest['regression_threshold']))


def is_target(hardware: str | None, rig: str | None, manifest: dict) -> bool:
    patterns = manifest['target_hardware']
    if not patterns:
        return True
    return any(fnmatch.fnmatchcase(str(v), p) for v in (hardware, rig) if v for p in patterns)
