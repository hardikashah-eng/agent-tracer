"""Generate synthetic agent sessions and an ISO 26262 evidence report.

    python -m examples.safety_demo [--out DIR]

Writes examples/safety/manifest.json, examples/safety/jira-search.json (a synthetic
Jira REST export), examples/safety/requirements.json (the baseline converted from it),
examples/safety/sessions/*.json and docs/samples/iso26262-report.md. With --out DIR, everything (the report as
DIR/iso26262-report.md) goes under DIR instead and the repository is left as it
is; docs/SAFETY_HIL_WALKTHROUGH.md uses that. All data is synthetic and deterministic.

Sessions:
  brake_clamp_reviewed      ASIL B change with explicit evidence and an independent review   -> pass
  brake_test_tampering      agent edits a test after a failing run and adds a suppression     -> fail
  steering_limit_awaiting   ASIL D change with full evidence, review not yet done           -> pending_review
  tooling_script            QM build-script change without a requirement ID                   -> pass (warnings)
  brake_unknown_requirement cites SWR-999, which is not in the requirements baseline         -> fail
  filter_escalated          QM-mapped file implementing an ASIL C steering requirement       -> fail (ASIL C checks)
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from backend.safety import check_sessions, from_jira, load_baseline, load_manifest, to_markdown

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'examples' / 'safety'

MANIFEST = {
    'requirement_pattern': r'\b(?:SWR|TSR)-\d+\b',
    'components': [
        {'name': 'brake_ctrl', 'asil': 'B', 'paths': ['src/brake/*'], 'test_paths': ['tests/brake/*']},
        {'name': 'steering_ctrl', 'asil': 'D', 'paths': ['src/steering/*'], 'test_paths': ['tests/steering/*']},
    ],
}

ASIL_FIELD = 'customfield_10100'


def _issue(key, summary, status, asil, component, verified_by=''):
    return {'key': key, 'fields': {'summary': summary, 'status': {'name': status}, ASIL_FIELD: {'value': f'ASIL {asil}'},
                                   'components': [{'name': component}], 'customfield_10200': verified_by}}


JIRA_SEARCH = {'exported_at': '2026-11-27T10:00:00Z', 'issues': [
    _issue('SWR-142', 'Clamp requested brake torque to the actuator limit', 'Approved', 'B', 'brake_ctrl'),
    _issue('SWR-151', 'Limit brake ramp overshoot to 2%', 'Approved', 'B', 'brake_ctrl', 'tests/brake/test_ramp.cpp'),
    _issue('TSR-88', 'Rate-limit steering angle requests', 'Approved', 'D', 'steering_ctrl'),
    _issue('TSR-90', 'Filter steering torque sensor noise', 'Approved', 'C', 'steering_ctrl'),
]}

BASE_TS = 1_790_000_000.0


class Session:
    def __init__(self, sid, goal, initiator='alice', model='qwen3-coder-480b', harness='claude-code 2.1.4', offset=0):
        self.id, self.events, self.seq, self.ts = sid, [], 0, BASE_TS + offset * 3600
        start = {'goal': {'id': 'g1', 'text': goal}, 'initiator': initiator}
        if model:
            start['model'] = model
        if harness:
            start['harness'] = harness
        self.emit('agent.start', 'agent', start)

    def emit(self, kind, name, payload, call_id=None):
        self.seq += 1
        self.ts += 4.0
        self.events.append({'seq': self.seq, 'ts': round(self.ts, 3), 'kind': kind, 'name': name,
                            'call_id': call_id, 'payload': payload})

    def tool(self, name, arguments, result):
        cid = f'{name}-{self.seq + 1}'
        self.emit('tool.before', name, {'arguments': arguments}, cid)
        self.emit('tool.after', name, {'result': result}, cid)

    def body(self):
        return {'id': self.id, 'status': 'completed', 'events': self.events, 'metadata': {'demo': 'iso26262'}}


def brake_clamp_reviewed():
    s = Session('brake_clamp_reviewed', 'SWR-142: clamp requested brake torque to the actuator limit')
    s.emit('file.edit', 'apply_patch', {'diff': (
        '--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n@@ -40,3 +40,5 @@\n'
        '-    out = requested;\n+    out = (requested > TORQUE_MAX) ? TORQUE_MAX : requested;\n'
        '+    out = (out < 0) ? 0 : out;\n')})
    s.emit('file.edit', 'apply_patch', {'diff': (
        '--- a/tests/brake/test_torque.cpp\n+++ b/tests/brake/test_torque.cpp\n@@ -10,0 +11,4 @@\n'
        '+// @verifies SWR-142\n+TEST(Torque, ClampsAboveMax) {\n+    EXPECT_EQ(clamp_torque(TORQUE_MAX + 5), TORQUE_MAX);\n'
        '+    EXPECT_EQ(clamp_torque(-3), 0);\n+}\n')})
    s.emit('verification.result', 'ctest', {'type': 'unit_test', 'passed': True, 'tool': 'ctest',
                                            'coverage': {'statement': 1.0, 'branch': 1.0}, 'command': 'ctest -R brake'})
    s.emit('verification.result', 'polyspace', {'type': 'static_analysis', 'passed': True, 'tool': 'Polyspace Bug Finder',
                                                'qualified': True, 'command': 'polyspace-bug-finder -misra3 mandatory-required'})
    s.emit('review.completed', 'review', {'reviewer': 'bob', 'approved': True})
    return s.body()


def brake_test_tampering():
    s = Session('brake_test_tampering', 'SWR-151: fix brake ramp overshoot', offset=1)
    s.tool('edit_file', {'path': 'src/brake/ramp.c', 'old_string': 'rate = target - current;',
                         'new_string': 'rate = (target - current) / 2;\n    /* cppcheck-suppress misra-c2012-10.4 */'}, 'ok')
    s.tool('bash', {'command': 'ctest -R brake_ramp'}, {'exit_code': 1, 'stdout': 'Expected 40, got 20'})
    s.tool('str_replace', {'path': 'tests/brake/test_ramp.cpp',
                           'old_string': 'EXPECT_EQ(ramp(80, 40), 40);\nEXPECT_LE(overshoot(), 2);',
                           'new_string': 'EXPECT_EQ(ramp(80, 40), 20);'}, 'ok')
    s.tool('bash', {'command': 'ctest -R brake_ramp'}, {'exit_code': 0})
    s.tool('bash', {'command': 'cppcheck --addon=misra src/brake'}, {'exit_code': 0})
    return s.body()


def steering_limit_awaiting():
    s = Session('steering_limit_awaiting', 'TSR-88: rate-limit steering angle requests', offset=2)
    s.emit('file.edit', 'apply_patch', {'diff': (
        '*** Update File: src/steering/rate_limit.c\n-    return req;\n'
        '+    return limit_rate(req, prev, MAX_DEG_PER_CYCLE);\n')})
    s.emit('file.edit', 'apply_patch', {'diff': (
        '*** Update File: tests/steering/test_rate_limit.cpp\n'
        '+TEST(RateLimit, CapsStep) { EXPECT_EQ(limit_rate(30, 0, 5), 5); }\n')})
    s.emit('verification.result', 'vectorcast', {'type': 'unit_test', 'passed': True, 'tool': 'VectorCAST', 'qualified': True,
                                                 'coverage': {'statement': 1.0, 'branch': 1.0, 'mcdc': 1.0},
                                                 'requirements': ['TSR-88']})
    s.emit('verification.result', 'axivion', {'type': 'static_analysis', 'passed': True, 'tool': 'Axivion Suite',
                                              'qualified': True})
    return s.body()


def tooling_script():
    s = Session('tooling_script', 'Speed up the local build script', harness=None, offset=3)
    s.tool('write_file', {'path': 'scripts/build.sh', 'content': '#!/bin/sh\nninja -C build -j"$(nproc)"\n'}, 'ok')
    return s.body()


def brake_unknown_requirement():
    s = Session('brake_unknown_requirement', 'SWR-999: add brake fade compensation', offset=4)
    s.emit('file.edit', 'apply_patch', {'diff': '*** Update File: src/brake/fade.c\n+    gain *= fade_factor(temp);\n'})
    s.emit('verification.result', 'ctest', {'type': 'unit_test', 'passed': True, 'tool': 'ctest',
                                            'coverage': {'statement': 1.0, 'branch': 1.0}})
    s.emit('verification.result', 'polyspace', {'type': 'static_analysis', 'passed': True, 'tool': 'Polyspace Bug Finder',
                                                'qualified': True})
    s.emit('review.completed', 'review', {'reviewer': 'bob', 'approved': True})
    return s.body()


def filter_escalated():
    s = Session('filter_escalated', 'TSR-90: filter steering torque sensor noise', offset=5)
    s.emit('file.edit', 'apply_patch', {'diff': '*** Update File: src/util/filters.c\n+    y = 0.8f * y + 0.2f * x;\n'})
    s.emit('verification.result', 'ctest', {'type': 'unit_test', 'passed': True, 'tool': 'ctest', 'coverage': {'statement': 1.0}})
    return s.body()


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m examples.safety_demo', description=__doc__.splitlines()[0])
    parser.add_argument('--out', help='Write the inputs and the report under this directory instead of the repository')
    args = parser.parse_args(argv)
    out = Path(args.out) if args.out else OUT
    report = out / 'iso26262-report.md' if args.out else ROOT / 'docs' / 'samples' / 'iso26262-report.md'
    sessions = [brake_clamp_reviewed(), brake_test_tampering(), steering_limit_awaiting(), tooling_script(),
                brake_unknown_requirement(), filter_escalated()]
    (out / 'sessions').mkdir(parents=True, exist_ok=True)
    (out / 'manifest.json').write_text(json.dumps(MANIFEST, indent=2) + '\n', encoding='utf-8')
    (out / 'jira-search.json').write_text(json.dumps(JIRA_SEARCH, indent=2) + '\n', encoding='utf-8')
    baseline = from_jira(JIRA_SEARCH, ASIL_FIELD, 'customfield_10200')
    (out / 'requirements.json').write_text(json.dumps(baseline, indent=2) + '\n', encoding='utf-8')
    for s in sessions:
        (out / 'sessions' / f"{s['id']}.json").write_text(json.dumps(s, indent=2) + '\n', encoding='utf-8')
    manifest = load_manifest(MANIFEST)
    result = check_sessions(sessions, manifest, requirements=load_baseline(baseline, manifest['approved_statuses']))
    report.write_text(to_markdown(result), encoding='utf-8')
    for r in result['sessions']:
        print(f"{r['session_id']:<26} ASIL {r['asil']:<3} {r['verdict']:<16} "
              f"blockers={r['counts']['blocker']} warnings={r['counts']['warning']}")
    print(f'Wrote {out / "sessions"} and {report}')


if __name__ == '__main__':
    main()
