"""Coverage reported under lcov/gcovr/Cobertura/istanbul key names must satisfy VERIF-002.

No FastAPI import here, so this file runs where the API extras are not installed.
"""
import pytest

from backend.safety import check_session, load_manifest
from backend.safety.extract import _coverage

MANIFEST = load_manifest({'components': [
    {'name': 'brake', 'asil': 'B', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']},
]})
SRC = '--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n-    out = req;\n+    out = clamp(req);\n'
TEST = '--- a/tests/brake/test_torque.cpp\n+++ b/tests/brake/test_torque.cpp\n+    EXPECT_EQ(clamp(9), 5);\n'


def _session(coverage):
    events = []

    def emit(kind, name, payload):
        events.append({'seq': len(events) + 1, 'kind': kind, 'name': name, 'payload': payload})

    emit('agent.start', 'agent', {'goal': {'id': 'g1', 'text': 'SWR-1: fix clamp'}, 'initiator': 'alice'})
    emit('file.edit', 'apply_patch', {'diff': SRC})
    emit('file.edit', 'apply_patch', {'diff': TEST})
    emit('verification.result', 'unit_test',
         {'type': 'unit_test', 'passed': True, 'tool': 'gcovr', 'qualified': True, 'coverage': coverage})
    emit('verification.result', 'static_analysis',
         {'type': 'static_analysis', 'passed': True, 'tool': 'static_analysis', 'qualified': True})
    emit('review.completed', 'review', {'reviewer': 'bob', 'approved': True})
    return {'id': 't', 'events': events}


def _verif002(coverage):
    report = check_session(_session(coverage), MANIFEST)
    return sorted(f['title'] for f in report['findings'] if f['rule'] == 'VERIF-002'), report['verdict']


@pytest.mark.parametrize('coverage', [
    {'lines': 100, 'branches': 100},                         # lcov / genhtml summary names
    {'statements': 100.0, 'branches': 100.0},                # istanbul totals flattened
    {'line_percent': 100.0, 'branch_percent': 100.0},        # gcovr --json-summary
    {'line-rate': 1.0, 'branch-rate': 1.0},                  # Cobertura XML attributes
    {'lines': {'pct': 100}, 'branches': {'pct': 100}},       # istanbul/nyc json-summary
    {'statement': 100, 'branch': 1.0},                       # canonical names still work
])
def test_full_coverage_under_tool_key_names_passes(coverage):
    assert _verif002(coverage) == ([], 'pass')


def test_low_coverage_under_tool_key_names_is_below_target_not_missing():
    titles, verdict = _verif002({'line_percent': 92.0, 'branch_percent': 100.0})
    assert titles == ['statement coverage below target']
    assert verdict == 'fail'


def test_percent_suffix_is_always_a_percentage():
    # gcovr reports 0.5 meaning half a percent; the bare-number heuristic would read it as 50%.
    assert _coverage({'line_percent': 0.5}) == {'statement': 0.005}
    assert _coverage({'branch-rate': 0.5}) == {'branch': 0.5}


def test_aliases_and_ignored_values():
    assert _coverage({'MC/DC': 0.5, 'Decisions': 80, 'functions': 100}) == {'mcdc': 0.5, 'branch': 0.8, 'function': 1.0}
    assert _coverage({'lines': 'n/a', 'branches': True, 'statements': {'total': 10}}) == {}
    assert _coverage(None) == {} and _coverage([1, 2]) == {}
