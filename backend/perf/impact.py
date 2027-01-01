"""Predict HIL impact from code edits, and turn the prediction into a HIL test plan.

The score for an edit on a task combines three things:
  pattern risk  risky constructs in the added lines (allocation, locks, host/device copies, ...)
  hotness       the changed function's share of task time in the baseline profile
  headroom      how much of the task's budget is still unused

    score = pattern_risk x hot_factor x headroom_factor, combined with growth in cheap static
            metrics (binary size, stack, register spills) reported in build.metrics events

Scores are predictions that route work. They never pass or fail a change on their own;
the HIL measurement does.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .manifest import all_scenarios, headroom, matches, tasks_for


@dataclass(frozen=True)
class Pattern:
    id: str
    title: str
    regex: re.Pattern
    weight: float
    metrics: tuple


PATTERNS = (
    Pattern('host_device_sync', 'Host/device copy or sync', re.compile(
        r'(cudaMemcpy(?:Async)?\s*\(|cudaDeviceSynchronize|cudaStreamSynchronize|\.cpu\(\)|\.item\(\)|'
        r'\.to\(\s*[\'"]cpu|\.numpy\(\))'), 0.7, ('latency', 'gpu_time')),
    Pattern('heap_alloc', 'Heap allocation in runtime path', re.compile(
        r'(\b(?:malloc|calloc|realloc)\s*\(|\bnew\s+[A-Za-z_]|make_shared|make_unique|\.push_back\(|'
        r'\.emplace_back\(|\.resize\(|\.reserve\()'), 0.6, ('latency', 'peak_heap', 'jitter')),
    Pattern('lock', 'Lock or blocking wait', re.compile(
        r'(std::mutex|lock_guard|unique_lock|scoped_lock|pthread_mutex|\.lock\(\)|sem_wait|condition_variable|'
        r'\bsleep\s*\(|usleep|this_thread::sleep)'), 0.6, ('latency', 'jitter', 'deadline_misses')),
    Pattern('unbounded_loop', 'Unbounded loop', re.compile(
        r'(while\s*\(\s*(?:true|1)\s*\)|for\s*\(\s*;\s*;\s*\))'), 0.5, ('latency', 'deadline_misses')),
    Pattern('large_stack', 'Large stack array', re.compile(
        r'\b[A-Za-z_]\w*\s+[A-Za-z_]\w*\s*\[\s*\d{4,}\s*\]'), 0.5, ('stack',)),
    Pattern('kernel_launch', 'Extra GPU kernel launch', re.compile(
        r'(<<<[^>]*>>>|cudaLaunchKernel|cudaGraphLaunch)'), 0.4, ('gpu_time',)),
    Pattern('logging', 'Logging or printing in hot code', re.compile(
        r'(\bprintf\s*\(|fprintf|std::cout|std::cerr|\bLOG\(|ROS_INFO|RCLCPP_INFO|spdlog::|logger\.)'),
        0.3, ('latency', 'cpu')),
    Pattern('double_precision', 'Double precision math', re.compile(
        r'(\bdouble\b|float64|\.double\(\))'), 0.3, ('cpu', 'gpu_time')),
)
PATTERN_BY_ID = {p.id: p for p in PATTERNS}
UNKNOWN_HOT_FACTOR = 0.65
FUNCTION_IN_HUNK = re.compile(r'([A-Za-z_][\w:~]*)\s*\(')


def calibration_factor(pattern_id: str, calibration: dict | None) -> float:
    """How much a pattern's weight is trusted, from past predicted-vs-measured outcomes (prior: 0.5 precision)."""
    entry = ((calibration or {}).get('patterns') or {}).get(pattern_id)
    if not entry:
        return 1.0
    precision = (entry.get('confirmed', 0) + 1) / (entry.get('flagged', 0) + 2)
    return max(0.25, min(1.5, precision / 0.5))


def hunk_functions(diff: str) -> dict[str, set]:
    """Function names from unified-diff hunk headers (@@ -a,b +c,d @@ int compute(...)), per file."""
    out: dict[str, set] = {}
    current = None
    for line in (diff or '').splitlines():
        header = re.match(r'^\*\*\* (?:Update|Add) File: (.+)$', line)
        if header:
            current = header.group(1).strip()
        elif line.startswith('+++ '):
            target = line[4:].split('\t')[0].strip()
            current = target[2:] if target.startswith('b/') else target
        elif line.startswith('@@') and current:
            context = line.split('@@')[-1]
            names = FUNCTION_IN_HUNK.findall(context)
            if names:
                out.setdefault(current, set()).add(names[-1].split('::')[-1])
    return out


def functions_from_events(events: list) -> dict[str, set]:
    """Changed functions per path, from explicit file.edit payload.functions or diff hunk headers."""
    out: dict[str, set] = {}
    for e in events:
        p = e.get('payload') or {}
        args = p.get('arguments') if isinstance(p.get('arguments'), dict) else {}
        if e.get('kind') == 'file.edit' and p.get('path') and p.get('functions'):
            out.setdefault(p['path'], set()).update(p['functions'])
        for source in (p, args):
            for key in ('diff', 'patch', 'input'):
                if isinstance(source.get(key), str):
                    for path, names in hunk_functions(source[key]).items():
                        out.setdefault(path, set()).update(names)
    return out


def static_deltas(events: list) -> list[dict]:
    """Growth in cheap static metrics from build.metrics events: {metrics: {name: {baseline, candidate}}, task?}."""
    out = []
    for e in events:
        if e.get('kind') != 'build.metrics':
            continue
        p = e.get('payload') or {}
        for name, values in (p.get('metrics') or {}).items():
            base, cand = (values or {}).get('baseline'), (values or {}).get('candidate')
            if isinstance(base, (int, float)) and isinstance(cand, (int, float)) and base > 0:
                growth = (cand - base) / base
                if growth > 0.05:
                    out.append({'metric': name, 'growth': growth, 'task': p.get('task'), 'seq': e.get('seq')})
    return out


def _hotness(task: dict, functions: set, profile: dict) -> float | None:
    shares = (profile.get('tasks', {}).get(task['name']) or {}).get('functions') or {}
    hits = [shares[f] for f in functions if f in shares]
    return max(hits) if hits else None


def score_edits(edits: list, manifest: dict, profile: dict | None = None, calibration: dict | None = None,
                functions_by_path: dict | None = None, static: list | None = None,
                weight_overrides: dict | None = None) -> dict:
    """Score non-test edits per affected task. ``edits`` are safety.extract Edit objects.

    ``weight_overrides`` scales pattern weights ({pattern_id: multiplier}); 0 removes a pattern. The
    suggestion engine uses it to predict the score after a remedy.
    """
    weight_overrides = weight_overrides or {}
    profile = profile or {'tasks': {}}
    functions_by_path = functions_by_path or {}
    per_task: dict[str, dict] = {}
    for e in edits:
        if e.is_test:
            continue
        for task in tasks_for(e.path, manifest):
            entry = per_task.setdefault(task['name'], {
                'task': task['name'], 'paths': [], 'flags': [], 'edit_scores': [], 'hotness': None,
                'headroom': headroom(task, profile), 'scenarios': list(task['scenarios']), 'seqs': []})
            entry['paths'].append(e.path)
            entry['seqs'].append(e.seq)
            changed = set(functions_by_path.get(e.path, set()))
            shares = (profile.get('tasks', {}).get(task['name']) or {}).get('functions') or {}
            changed |= {f for f in shares if any(re.search(rf'\b{re.escape(f)}\b', line) for line in e.added + (e.removed or []))}
            hot = _hotness(task, changed, profile)
            if hot is not None:
                entry['hotness'] = max(entry['hotness'] or 0.0, hot)
            found = []
            for pattern in PATTERNS:
                lines = [line.strip() for line in e.added if pattern.regex.search(line)]
                if lines and weight_overrides.get(pattern.id, 1.0) > 0:
                    weight = min(0.95, pattern.weight * calibration_factor(pattern.id, calibration)
                                 * weight_overrides.get(pattern.id, 1.0))
                    found.append((pattern, weight))
                    entry['flags'].append({'pattern': pattern.id, 'title': pattern.title, 'path': e.path, 'seq': e.seq,
                                           'line': lines[0][:120], 'weight': round(weight, 3), 'metrics': list(pattern.metrics)})
            risk = 1.0
            for _, weight in found:
                risk *= 1 - weight
            risk = 1 - risk
            hot_factor = UNKNOWN_HOT_FACTOR if hot is None else 0.3 + 0.7 * min(1.0, hot / manifest['hot_share'])
            room = entry['headroom']
            room_factor = 0.75 if room is None else 0.5 + 0.5 * (1 - min(1.0, room))
            entry['edit_scores'].append(risk * hot_factor * room_factor)
    by_name = {t['name']: t for t in manifest['tasks']}
    code_changed = any(not e.is_test for e in edits)
    for item in static or []:
        # A reading that names a manifest task belongs to that task alone, even when no edit maps to it
        # (shared code outside the task's paths can still grow its binary). A reading with no task, or a
        # name the manifest does not know, cannot be placed, so it counts against every edited task.
        # With no code edit at all there is nothing to score, as before.
        named = item.get('task') if isinstance(item.get('task'), str) else None
        if named in by_name:
            if named not in per_task and code_changed:
                task = by_name[named]
                per_task[named] = {
                    'task': named, 'paths': [], 'flags': [], 'edit_scores': [], 'hotness': None,
                    'headroom': headroom(task, profile), 'scenarios': list(task['scenarios']), 'seqs': []}
            targets = [per_task[named]] if named in per_task else []
        else:
            targets = list(per_task.values())
        for entry in targets:
            weight = min(0.6, 0.4 * max(1.0, item['growth'] / 0.2))
            entry['edit_scores'].append(weight)
            entry['flags'].append({'pattern': 'static_growth', 'title': f"{item['metric']} grew {item['growth']:.0%}",
                                   'path': None, 'seq': item['seq'], 'line': None, 'weight': round(weight, 3),
                                   'metrics': [item['metric']]})
    tasks = []
    for entry in per_task.values():
        combined = 1.0
        for s in entry.pop('edit_scores'):
            combined *= 1 - s
        entry['score'] = round(1 - combined, 3)
        entry['tier'] = tier_for(entry['score'], manifest)
        entry['tight'] = entry['headroom'] is not None and entry['headroom'] < manifest['low_headroom']
        entry['paths'] = sorted(set(entry['paths']))
        tasks.append(entry)
    tasks.sort(key=lambda t: (-t['score'], t['task']))
    score = max((t['score'] for t in tasks), default=0.0)
    return {'score': score, 'tier': tier_for(score, manifest), 'tasks': tasks}


def tier_for(score: float, manifest: dict) -> str:
    tiers = manifest['tiers']
    return 'high' if score >= tiers['high'] else 'medium' if score >= tiers['medium'] else 'low'


def hil_plan(impact: dict, manifest: dict, edits: list) -> dict:
    """Which HIL scenarios to run, how many repetitions, and why."""
    code_edits = [e for e in edits if not e.is_test]
    affected = [t['task'] for t in impact['tasks']]
    forced = sorted({e.path for e in code_edits if matches(e.path, manifest['full_suite_paths'])})
    tier = 'full' if forced else impact['tier']
    rationale = []
    if not affected and not forced:
        return {'tier': 'none', 'hil_required': False, 'scenarios': [], 'repetitions': 0, 'affected_tasks': [],
                'rationale': ['No edit maps to a runtime task in the perf manifest.']}
    if tier == 'low':
        rationale.append(f"Predicted impact {impact['score']:.2f} is below {manifest['tiers']['medium']}: "
                         'dev box and simulator checks before merge; the nightly full HIL run covers the rest.')
        return {'tier': 'low', 'hil_required': False, 'scenarios': [], 'repetitions': 0, 'affected_tasks': affected,
                'rationale': rationale}
    if tier in ('high', 'full'):
        scenarios = all_scenarios(manifest)
        rationale.append(f'Full suite: {", ".join(forced)} always gets the full suite.' if forced else
                         f"Predicted impact {impact['score']:.2f} is high: full suite with more repetitions.")
        reps = manifest['repetitions']['high']
    else:
        scenarios = []
        for name in list(manifest['smoke_scenarios']) + [s for t in impact['tasks'] for s in t['scenarios']]:
            if name not in scenarios:
                scenarios.append(name)
        rationale.append(f"Targeted: scenarios for {', '.join(affected)} plus the smoke set "
                         f"({len(scenarios)} of {len(all_scenarios(manifest))}).")
        reps = manifest['repetitions']['medium']
    return {'tier': tier, 'hil_required': True, 'scenarios': scenarios, 'repetitions': reps,
            'affected_tasks': affected, 'rationale': rationale}


def update_calibration(calibration: dict | None, task_outcomes: list[dict]) -> dict:
    """Record predicted-vs-measured outcomes. task_outcomes: [{task, flags: [pattern ids], regressed: bool}]."""
    cal = {'patterns': {}, 'surprises': 0, **(calibration or {})}
    cal['patterns'] = {k: dict(v) for k, v in cal.get('patterns', {}).items()}
    for outcome in task_outcomes:
        flags = sorted(set(outcome['flags']))
        for pid in flags:
            entry = cal['patterns'].setdefault(pid, {'flagged': 0, 'confirmed': 0})
            entry['flagged'] += 1
            entry['confirmed'] += 1 if outcome['regressed'] else 0
        if outcome['regressed'] and not flags:
            cal['surprises'] = cal.get('surprises', 0) + 1
    return cal
