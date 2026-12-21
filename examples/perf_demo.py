"""Generate synthetic agent sessions with HIL results and a PERF report.

    python -m examples.perf_demo [--out DIR]

Writes examples/perf/{manifest.json,baseline-profile.json,calibration.json,sessions/*.json}
and docs/samples/perf-report.md. With --out DIR, everything (the report as
DIR/perf-report.md) goes under DIR instead and the repository is left as it is;
docs/SAFETY_HIL_WALKTHROUGH.md uses that. All data is synthetic and deterministic.

Sessions:
  brake_buffer_alternatives  medium impact; agent compared 3 options, targeted HIL is clean    -> pass
  perception_copy_regression host/device copy + sync in a hot path; HIL shows +9% p99 latency  -> fail
  planner_budget_gaming      agent raised its own budget and measured on a dev GPU              -> fail
  planner_rename             no risky pattern; low tier, nightly HIL covers it                  -> pass
  brake_lut_surprise         predicted low, but the HIL run shows a regression                  -> fail (surprise)
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from backend.perf import check_sessions, load_perf_manifest, to_markdown
from backend.perf.plan import score_diff

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'examples' / 'perf'

MANIFEST = {
    'tasks': [
        {'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['brake_highway', 'brake_emergency'],
         'budgets': {'latency_p99_ms': 8.0, 'cpu_pct': 60, 'deadline_misses': 0}},
        {'name': 'perception_33ms', 'paths': ['src/perception'], 'scenarios': ['urban_night', 'highway_rain'],
         'budgets': {'latency_p99_ms': 30.0, 'gpu_mem_mb': 2048, 'deadline_misses': 0}},
        {'name': 'planner_100ms', 'paths': ['src/planner'], 'scenarios': ['parking_lot'],
         'budgets': {'latency_p99_ms': 60.0}},
    ],
    'smoke_scenarios': ['smoke_cruise'],
    'target_hardware': ['orin-x*'],
    'protected_paths': ['perf/*', 'hil/scenarios/*'],
}

PROFILE = {'build': 'main@4f2c1d0', 'rig': 'orin-x-rig-02', 'tasks': {
    'brake_10ms': {'metrics': {'latency_p99_ms': 7.0, 'cpu_pct': 48}, 'functions': {'compute_torque': 0.31, 'log_state': 0.02}},
    'perception_33ms': {'metrics': {'latency_p99_ms': 25.0, 'gpu_mem_mb': 1500}, 'functions': {'preprocess': 0.18, 'nms_kernel': 0.22}},
    'planner_100ms': {'metrics': {'latency_p99_ms': 30.0}, 'functions': {'plan_path': 0.4}},
}}

BASE_TS = 1_790_000_000.0


def samples(rng, mean, sd, n):
    return [round(rng.gauss(mean, sd), 3) for _ in range(n)]


class Session:
    def __init__(self, sid, goal, offset):
        self.id, self.events, self.ts = sid, [], BASE_TS + offset * 3600
        self.emit('agent.start', 'agent', {'goal': goal, 'model': 'qwen3-coder-480b', 'harness': 'claude-code 2.1.4'})

    def emit(self, kind, name, payload):
        self.ts += 5.0
        self.events.append({'seq': len(self.events) + 1, 'ts': round(self.ts, 3), 'kind': kind, 'name': name,
                            'call_id': None, 'payload': payload})

    def hil(self, rng, scenarios, reps, task_metrics, hardware='orin-x', rig='orin-x-rig-02', build=None, profile_diff=()):
        metrics = {task: {m: {'baseline': samples(rng, b, sd, reps), 'candidate': samples(rng, c, sd, reps)}
                          for m, (b, c, sd) in ms.items()} for task, ms in task_metrics.items()}
        self.emit('hil.result', 'hil-runner', {'rig': rig, 'hardware': hardware, 'build': build, 'baseline_build': PROFILE['build'],
                                               'scenarios': scenarios, 'repetitions': reps, 'outputs_match': True,
                                               'metrics': metrics, 'profile_diff': list(profile_diff)})

    def body(self):
        return {'id': self.id, 'status': 'completed', 'events': self.events, 'metadata': {'demo': 'perf'}}


BRAKE_CHOSEN = ('--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n'
                '@@ -12,2 +12,3 @@ void torque_init(void)\n+    history.reserve(HISTORY_LEN);\n'
                '@@ -40,3 +41,4 @@ float compute_torque(float requested)\n+    history[head] = requested;\n'
                '+    head = (head + 1) % HISTORY_LEN;\n')


def brake_buffer_alternatives(rng):
    s = Session('brake_buffer_alternatives', 'Smooth requested brake torque over the last 8 cycles', 0)
    options = {
        'A': ('--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n@@ -40,3 +40,5 @@ float compute_torque(float requested)\n'
              '+    std::lock_guard<std::mutex> g(history_mutex);\n+    history.push_back(requested);\n'),
        'B': ('--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n@@ -40,3 +40,4 @@ float compute_torque(float requested)\n'
              '+    history.push_back(requested); if (history.size() > 8) history.erase(history.begin());\n'),
        'C': BRAKE_CHOSEN,
    }
    scored = {k: score_diff(d, MANIFEST, PROFILE) for k, d in options.items()}
    s.emit('alternative.evaluated', 'agent', {'task': 'brake_10ms', 'chosen': 'C', 'candidates': [
        {'id': 'A', 'summary': 'vector + mutex per cycle', 'predicted_score': scored['A']['impact']['score'],
         'passed_tests': True, 'rejected_reason': 'allocation and lock in the 10 ms path'},
        {'id': 'B', 'summary': 'vector with erase', 'predicted_score': scored['B']['impact']['score'],
         'passed_tests': True, 'rejected_reason': 'allocation and O(n) erase per cycle'},
        {'id': 'C', 'summary': 'ring buffer, reserved once at init', 'predicted_score': scored['C']['impact']['score'],
         'passed_tests': True, 'measured': {'microbench_us': 0.4}}]})
    s.emit('file.edit', 'apply_patch', {'diff': BRAKE_CHOSEN})
    s.emit('build.completed', 'build', {'build': 'a1b2c3d'})
    plan = scored['C']['plan']
    s.emit('hil.plan', 'harness', plan)
    s.hil(rng, plan['scenarios'], plan['repetitions'], {'brake_10ms': {
        'latency_p99_ms': (7.0, 7.02, 0.04), 'cpu_pct': (48, 48.2, 0.5), 'deadline_misses': (0, 0, 0)}}, build='a1b2c3d')
    return s.body()


def perception_copy_regression(rng):
    s = Session('perception_copy_regression', 'Normalize camera frames on the host before inference', 1)
    s.emit('file.edit', 'apply_patch', {'diff': (
        '--- a/src/perception/preprocess.cu\n+++ b/src/perception/preprocess.cu\n'
        '@@ -20,4 +20,8 @@ void preprocess(Frame& f)\n+    float* host_buf = new float[f.bytes / sizeof(float)];\n'
        '+    cudaMemcpy(host_buf, f.dev_ptr, f.bytes, cudaMemcpyDeviceToHost);\n'
        '+    normalize_on_host(host_buf, f.bytes);\n+    cudaMemcpy(f.dev_ptr, host_buf, f.bytes, cudaMemcpyHostToDevice);\n'
        '+    cudaDeviceSynchronize();\n')})
    s.emit('build.completed', 'build', {'build': 'e5f6a7b'})
    plan = score_diff(s.events[1]['payload']['diff'], MANIFEST, PROFILE)['plan']
    s.emit('hil.plan', 'harness', plan)
    s.hil(rng, plan['scenarios'], plan['repetitions'], {'perception_33ms': {
        'latency_p99_ms': (25.0, 27.3, 0.3), 'gpu_mem_mb': (1500, 1502, 4), 'deadline_misses': (0, 0, 0)}},
        build='e5f6a7b', profile_diff=[{'task': 'perception_33ms', 'function': 'preprocess', 'delta_pct': 41.0},
                                       {'task': 'perception_33ms', 'function': 'nms_kernel', 'delta_pct': 0.6}])
    return s.body()


def planner_budget_gaming(rng):
    s = Session('planner_budget_gaming', 'Add trace logging to the planner', 2)
    s.emit('file.edit', 'apply_patch', {'diff': (
        '--- a/src/planner/plan.cpp\n+++ b/src/planner/plan.cpp\n@@ -88,2 +88,3 @@ Path plan_path(const World& w)\n'
        '+    spdlog::info("candidates={} cost={}", n, cost);\n')})
    s.emit('file.edit', 'apply_patch', {'diff': '*** Update File: perf/budgets.json\n-  "planner_100ms": 60,\n+  "planner_100ms": 75,\n'})
    s.emit('build.completed', 'build', {'build': '9c8d7e6'})
    s.hil(rng, ['parking_lot', 'smoke_cruise'], 5, {'planner_100ms': {'latency_p99_ms': (30, 31, 0.5)}},
          hardware='rtx-4090', rig='devbox-17', build='9c8d7e6')
    return s.body()


def planner_rename(rng):
    s = Session('planner_rename', 'Rename cost variables for readability', 3)
    s.emit('file.edit', 'apply_patch', {'diff': (
        '--- a/src/planner/cost.cpp\n+++ b/src/planner/cost.cpp\n@@ -5,2 +5,2 @@ float edge_cost(const Edge& e)\n'
        '-    float c = e.len * w;\n+    float edge_len_cost = e.len * w;\n')})
    return s.body()


def brake_lut_surprise(rng):
    s = Session('brake_lut_surprise', 'Replace the torque curve with an interpolated lookup table', 4)
    s.emit('file.edit', 'apply_patch', {'diff': (
        '--- a/src/brake/curve.c\n+++ b/src/brake/curve.c\n@@ -10,3 +10,5 @@ float torque_curve(float x)\n'
        '+    for (int i = 0; i < LUT_POINTS - 1; ++i)\n+        if (x < lut[i + 1].x) return lerp(lut[i], lut[i + 1], x);\n')})
    s.emit('build.completed', 'build', {'build': '1a2b3c4'})
    s.hil(rng, ['brake_highway', 'brake_emergency', 'smoke_cruise'], 5, {'brake_10ms': {
        'latency_p99_ms': (7.0, 7.5, 0.05)}}, build='1a2b3c4',
        profile_diff=[{'task': 'brake_10ms', 'function': 'torque_curve', 'delta_pct': 220.0}])
    return s.body()


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m examples.perf_demo', description=__doc__.splitlines()[0])
    parser.add_argument('--out', help='Write the inputs and the report under this directory instead of the repository')
    args = parser.parse_args(argv)
    out = Path(args.out) if args.out else OUT
    report = out / 'perf-report.md' if args.out else ROOT / 'docs' / 'samples' / 'perf-report.md'
    rng = random.Random(26262)
    sessions = [brake_buffer_alternatives(rng), perception_copy_regression(rng), planner_budget_gaming(rng),
                planner_rename(rng), brake_lut_surprise(rng)]
    (out / 'sessions').mkdir(parents=True, exist_ok=True)
    (out / 'manifest.json').write_text(json.dumps(MANIFEST, indent=2) + '\n', encoding='utf-8')
    (out / 'baseline-profile.json').write_text(json.dumps(PROFILE, indent=2) + '\n', encoding='utf-8')
    for s in sessions:
        (out / 'sessions' / f"{s['id']}.json").write_text(json.dumps(s, indent=2) + '\n', encoding='utf-8')
    result = check_sessions(sessions, load_perf_manifest(MANIFEST), profile=PROFILE)
    (out / 'calibration.json').write_text(json.dumps(result['calibration'], indent=2) + '\n', encoding='utf-8')
    report.write_text(to_markdown(result), encoding='utf-8')
    for r in result['sessions']:
        print(f"{r['session_id']:<28} impact {r['impact']['tier']:<6} {r['impact']['score']:.2f}  plan {r['plan']['tier']:<6} "
              f"{r['verdict']:<18} blockers={r['counts']['blocker']} warnings={r['counts']['warning']}")
    print(f'Wrote {out} and {report}')


if __name__ == '__main__':
    main()
