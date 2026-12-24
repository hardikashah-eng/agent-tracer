"""Suggest how to reduce a change's HIL impact, with a predicted score for each remedy.

For every risky pattern the predictor flags, the playbook offers concrete
rewrites. Each remedy says what to do, what it costs (the trade-off) and how
to prove it is safe. Its predicted score comes from re-running the predictor
with that pattern's weight scaled by the remedy's ``residual`` (0 removes the
pattern; 0.5 halves it). Suggestions are ranked by predicted saving, and
remedies confirmed by HIL in the past rank higher.

When a HIL run failed, the profile diff names the functions that got slower.
Flags in those functions are marked ``targeted`` and listed first.

Guardrails: no remedy raises budgets, edits scenarios, skips work, drops frames
or changes outputs. A remedy that changes numerics says so and requires a
tolerance check.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..safety.extract import extract
from ..safety.manifest import load_manifest
from .impact import PATTERN_BY_ID, functions_from_events, score_edits, tier_for
from .manifest import load_perf_manifest, load_profile

GUARDRAILS = [
    'Never raise budgets, edit scenario lists or change benchmark configs to make a change pass.',
    'Never skip work, drop frames, disable features or change outputs to make code faster.',
    'Remedies that change numerics (e.g. double to float) need an agreed tolerance and, for safety code, review.',
    'Every remedy must keep outputs identical to the golden reference (or within the agreed tolerance).',
]


@dataclass(frozen=True)
class Remedy:
    id: str
    title: str
    how: str
    tradeoff: str
    verify: str
    residual: float  # fraction of the pattern's weight left after the remedy


PLAYBOOK: dict[str, tuple[Remedy, ...]] = {
    'host_device_sync': (
        Remedy('keep_on_device', 'Keep the data on the device',
               'Do the host step in a kernel, or fuse it into the existing kernel, so no copy or sync is needed.',
               'Needs a device implementation of the host step.',
               'Outputs match the golden reference; kernel time appears in the profile.', 0.0),
        Remedy('async_pinned', 'Async copy from pinned memory, no device-wide sync',
               'Use cudaMemcpyAsync with pinned host memory on a stream; replace cudaDeviceSynchronize with an event '
               'wait where the data is consumed.',
               'The copy still costs bandwidth; ordering must be right.',
               'compute-sanitizer racecheck is clean; outputs match.', 0.5),
    ),
    'heap_alloc': (
        Remedy('preallocate_init', 'Allocate once at init and reuse',
               'Reserve fixed capacity in the init path and reuse the buffer every cycle; no allocation in the cycle.',
               'The capacity must cover the worst case.',
               'Assert the capacity is never exceeded; peak heap does not grow on HIL.', 0.0),
        Remedy('ring_buffer', 'Fixed-size ring buffer or std::array',
               'Replace the growing container with a fixed-size ring buffer indexed modulo its size.',
               'Oldest entries are overwritten when full.',
               'Unit test for wrap-around; outputs match.', 0.0),
        Remedy('object_pool', 'Task-owned object pool or arena',
               'Take objects from a pool or arena owned by the task instead of the general heap.',
               'Pool sizing and lifetime rules add code.',
               'Pool exhaustion is handled and tested; peak heap stable.', 0.2),
    ),
    'lock': (
        Remedy('spsc_queue', 'Lock-free single-producer/single-consumer queue',
               'Hand data between threads through a lock-free SPSC queue instead of a mutex.',
               'Only one producer and one consumer.',
               'ThreadSanitizer is clean; queue-full behaviour is defined and tested.', 0.0),
        Remedy('double_buffer', 'Double-buffer the shared state',
               'Write into a back buffer and publish it with one atomic index swap per cycle.',
               'Readers see data up to one cycle old.',
               'ThreadSanitizer is clean; the one-cycle delay is acceptable for the requirement.', 0.0),
        Remedy('move_off_rt', 'Move the blocking work off the real-time thread',
               'Do the blocking work on a non-real-time thread and pass the result to the task.',
               'Results arrive later; needs a hand-over mechanism.',
               'Deadline misses stay at zero on HIL.', 0.1),
    ),
    'unbounded_loop': (
        Remedy('bound_loop', 'Bound the loop',
               'Cap iterations at a worst-case maximum and handle hitting the cap explicitly.',
               'The cap must be justified.',
               'Worst-case scenario test or WCET analysis covers the cap.', 0.0),
        Remedy('precompute', 'Precompute or use a lookup table',
               'Move the iteration out of the cycle: precompute at init or index a table directly.',
               'Memory for the table; precision of the lookup.',
               'Outputs match within the agreed tolerance.', 0.0),
    ),
    'large_stack': (
        Remedy('static_buffer', 'Move the array off the stack',
               'Use a static or task-owned preallocated buffer instead of a large local array.',
               'Not reentrant unless the buffer is per task.',
               'Stack high-water mark drops on HIL; no shared-buffer races.', 0.0),
    ),
    'kernel_launch': (
        Remedy('fuse_kernels', 'Fuse with the neighbouring kernel',
               'Merge the new kernel into the one before or after it so the launch disappears.',
               'A larger kernel can use more registers.',
               'Outputs match; registers and spills checked in the compiler report.', 0.0),
        Remedy('cuda_graph', 'Capture the launches in a CUDA Graph',
               'Record the launch sequence once and replay it as a graph each cycle.',
               'Graph updates are needed when shapes change.',
               'Outputs match; launch overhead drops in the profile.', 0.4),
    ),
    'logging': (
        Remedy('trace_ring', 'Write to a lock-free trace ring buffer',
               'Record raw values to a ring buffer and format them off the hot path.',
               'Logs are delayed and need a reader.',
               'No formatting or I/O calls remain in the hot path.', 0.0),
        Remedy('debug_only', 'Compile it only in debug builds',
               'Guard the log behind a debug-build flag.',
               'No visibility in field builds.',
               'Release build contains no call; behaviour unchanged.', 0.0),
        Remedy('rate_limit', 'Rate-limit the log',
               'Log at most once per N cycles or on state change.',
               'Some events are not logged.',
               'Rate limit verified in a unit test.', 0.3),
    ),
    'double_precision': (
        Remedy('use_float', 'Use float where range and precision allow',
               'Switch to float and keep double only where the analysis shows it is needed.',
               'Numerics change: needs an agreed tolerance and, for safety code, review.',
               'Outputs within the agreed tolerance on the golden set.', 0.0),
    ),
    'static_growth': (
        Remedy('inspect_growth', 'Find the source of the growth',
               'Check new dependencies, inlining and template instantiations behind the size or stack growth.',
               'May need a refactor.',
               'Static metric back within 5% of main.', 0.5),
    ),
}


def remedy_confidence(remedy_id: str, calibration: dict | None) -> float:
    """How often this remedy was confirmed by HIL after being applied (prior 0.5), scaled 0.5x to 1.5x."""
    entry = ((calibration or {}).get('remedies') or {}).get(remedy_id)
    if not entry:
        return 1.0
    rate = (entry.get('confirmed', 0) + 1) / (entry.get('applied', 0) + 2)
    return max(0.5, min(1.5, rate / 0.5))


def suggest_for_edits(edits: list, manifest: dict, profile: dict | None = None, calibration: dict | None = None,
                      functions_by_path: dict | None = None, static: list | None = None,
                      profile_diff: list | None = None) -> dict:
    manifest = load_perf_manifest(manifest)
    profile = load_profile(profile)
    functions_by_path = functions_by_path or {}
    base = score_edits(edits, manifest, profile, calibration, functions_by_path, static)
    movers = {d.get('function'): d for d in profile_diff or [] if d.get('function') and (d.get('delta_pct') or 0) > 2}
    suggestions = []
    for task in base['tasks']:
        seen = set()
        for flag in task['flags']:
            key = (flag['pattern'], flag['path'])
            if key in seen or flag['pattern'] not in PLAYBOOK:
                continue
            seen.add(key)
            remedies = []
            for r in PLAYBOOK[flag['pattern']]:
                after = score_edits(edits, manifest, profile, calibration, functions_by_path, static,
                                    weight_overrides={flag['pattern']: r.residual})
                after_task = next((t for t in after['tasks'] if t['task'] == task['task']), None)
                score_after = after_task['score'] if after_task else 0.0
                remedies.append({'id': r.id, 'title': r.title, 'how': r.how, 'tradeoff': r.tradeoff, 'verify': r.verify,
                                 'score_after': score_after, 'saving': round(task['score'] - score_after, 3),
                                 'tier_after': tier_for(score_after, manifest),
                                 'confidence': remedy_confidence(r.id, calibration)})
            remedies.sort(key=lambda r: (-(r['saving'] * r['confidence']), r['id']))
            fns = functions_by_path.get(flag['path'], set()) if flag['path'] else set()
            hit = next((movers[f] for f in sorted(fns) if f in movers), None)
            suggestions.append({
                'id': f"{task['task']}:{flag['pattern']}:{flag['path']}", 'task': task['task'], 'pattern': flag['pattern'],
                'title': flag['title'], 'path': flag['path'], 'seq': flag['seq'], 'line': flag['line'],
                'score_before': task['score'], 'tier_before': task['tier'], 'hotness': task['hotness'],
                'headroom': task['headroom'], 'targeted': hit is not None,
                'target_reason': f"HIL profile: {hit['function']} {hit['delta_pct']:+.1f}%" if hit else None,
                'remedies': remedies})
    suggestions.sort(key=lambda s: (not s['targeted'], -(s['remedies'][0]['saving'] if s['remedies'] else 0), s['id']))
    combined = None
    if suggestions:
        best = {}
        for s in suggestions:
            if s['remedies']:
                pid, rid = s['pattern'], s['remedies'][0]['id']
                residual = next(r.residual for r in PLAYBOOK[pid] if r.id == rid)
                if pid not in best or residual < best[pid][0]:  # name the remedy whose residual is scored
                    best[pid] = residual, rid
        after = score_edits(edits, manifest, profile, calibration, functions_by_path, static,
                            weight_overrides={pid: res for pid, (res, _) in best.items()})
        combined = {'remedies': sorted({rid for _, rid in best.values()}), 'score_after': after['score'],
                    'tier_after': after['tier']}
    return {'score': base['score'], 'tier': base['tier'], 'suggestions': suggestions, 'combined': combined,
            'guardrails': GUARDRAILS}


def suggest_for_diff(diff: str, manifest, profile=None, calibration=None, profile_diff=None,
                     functions: dict | None = None) -> dict:
    events = [{'seq': 1, 'kind': 'file.edit', 'name': 'diff', 'payload': {'diff': diff}}]
    edits = extract(events, load_manifest()).edits
    fns = functions_from_events(events)
    for path, names in (functions or {}).items():
        fns.setdefault(path, set()).update(names)
    return suggest_for_edits(edits, manifest, profile, calibration, fns, None, profile_diff)


def record_remedy(calibration: dict | None, remedy_id: str, *, applied: bool = False, confirmed: bool = False) -> dict:
    cal = dict(calibration or {})
    remedies = {k: dict(v) for k, v in (cal.get('remedies') or {}).items()}
    entry = remedies.setdefault(remedy_id, {'applied': 0, 'confirmed': 0})
    entry['applied'] += 1 if applied else 0
    entry['confirmed'] += 1 if confirmed else 0
    cal['remedies'] = remedies
    return cal


def top_line(result: dict) -> str | None:
    """One-line hint for summaries: the best remedy for the top suggestion."""
    if not result['suggestions'] or not result['suggestions'][0]['remedies']:
        return None
    s = result['suggestions'][0]
    r = s['remedies'][0]
    where = s['target_reason'] or f"{s['path']}"
    return (f"Suggestion ({where}): {r['title'].lower()} for the {s['title'].lower()} — predicted {s['task']} impact "
            f"{s['score_before']:.2f} → {r['score_after']:.2f}. Run `hil suggest` for alternatives.")


def to_markdown(result: dict, limit: int = 5) -> str:
    """A review comment for a PR or the agent's summary."""
    if not result['suggestions']:
        return f"**HIL impact suggestions:** none — predicted impact {result['tier']} ({result['score']:.2f}).\n"
    lines = [f"**HIL impact suggestions** — predicted impact {result['tier']} ({result['score']:.2f})", '']
    if result.get('combined'):
        c = result['combined']
        lines += [f"Applying the top remedy for every flag: predicted {result['score']:.2f} → {c['score_after']:.2f} "
                  f"({c['tier_after']}).", '']
    for s in result['suggestions'][:limit]:
        target = f" — **{s['target_reason']}**" if s['targeted'] else ''
        lines += [f"**{s['title']}** in `{s['path']}` ({s['task']}){target}", '', f"`{s['line']}`" if s['line'] else '', '',
                  '| Remedy | Predicted impact | Trade-off | Prove it with |', '|---|---|---|---|']
        lines += [f"| {r['title']} | {s['score_before']:.2f} → {r['score_after']:.2f} ({r['tier_after']}) | {r['tradeoff']} | "
                  f"{r['verify']} |" for r in s['remedies']]
        lines.append('')
    lines += ['Guardrails: ' + ' '.join(GUARDRAILS)]
    return '\n'.join(line for line in lines if line is not None) + '\n'
