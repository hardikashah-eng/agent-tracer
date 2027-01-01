"""Finding text keeps the case of hardware names, build ids and verification types.

`str.capitalize()` lower-cases everything after the first character, so a
PERF-003 message named rig `Orin-X` as `orin-x` and build `SHA-ABC123` as
`sha-abc123`, and a VERIF-001 title named `MISRA_check` as `Misra check`.
No FastAPI here, so this file collects without the optional web stack.
"""
from backend.perf import check_session as perf_check, load_perf_manifest
from backend.safety import check_session as safety_check, load_manifest

PERF_MANIFEST = load_perf_manifest({
    'tasks': [{'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1'], 'budgets': {'lat': 8.0}}],
    'smoke_scenarios': ['smoke'], 'target_hardware': ['Orin-X'],
})
PROFILE = {'tasks': {'brake': {'metrics': {'lat': 7.2}}}}
DIFF = '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,3 @@ void f(void)\n+    v.push_back(x);\n'


def _perf_session(hardware, build, final_build):
    ev = [('agent.start', 'agent', {'goal': 'x'}), ('file.edit', 'apply_patch', {'diff': DIFF}),
          ('build.completed', 'build', {'build': final_build}),
          ('hil.result', 'hil', {'rig': 'r1', 'hardware': hardware, 'build': build, 'scenarios': ['smoke', 'b1'],
                                 'repetitions': 3, 'outputs_match': True,
                                 'metrics': {'brake': {'lat': {'baseline': [7.0, 7.0, 7.0], 'candidate': [7.0, 7.0, 7.0]}}}})]
    events = [{'seq': i + 1, 'kind': k, 'name': n, 'call_id': None, 'payload': p} for i, (k, n, p) in enumerate(ev)]
    return perf_check({'id': 't', 'events': events}, PERF_MANIFEST, profile=PROFILE)


def _perf003(report):
    return next(f for f in report['findings'] if f['rule'] == 'PERF-003' and f['severity'] == 'blocker')['observation']


def test_perf003_keeps_hardware_and_build_case():
    obs = _perf003(_perf_session('RTX-4090', 'SHA-ABC123', 'SHA-DEF456'))
    assert obs.startswith('Hardware RTX-4090 is not a target (Orin-X)'), obs
    assert 'measured build SHA-ABC123 is not the final build SHA-DEF456' in obs, obs


def test_perf003_build_only_message_keeps_build_case():
    obs = _perf003(_perf_session('Orin-X', 'Build-7A', 'Build-7B'))
    assert obs == 'Measured build Build-7A is not the final build Build-7B.', obs


def _verif_titles(vtype):
    manifest = load_manifest({
        'components': [{'name': 'brake', 'asil': 'A', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']}],
        'asil_requirements': {'A': {'required_verification': [vtype], 'coverage': {}}},
    })
    events = [{'seq': 1, 'kind': 'agent.start', 'name': 'agent', 'call_id': None,
               'payload': {'goal': {'id': 'g1', 'text': 'SWR-1: fix'}, 'initiator': 'a', 'model': 'm', 'harness': 'h'}},
              {'seq': 2, 'kind': 'file.edit', 'name': 'apply_patch', 'call_id': None,
               'payload': {'diff': '--- a/src/brake/t.c\n+++ b/src/brake/t.c\n-    a;\n+    b;\n'}}]
    report = safety_check({'id': 't', 'events': events}, manifest)
    return [f['title'] for f in report['findings'] if f['rule'] == 'VERIF-001']


def test_verif001_title_keeps_acronym_case():
    assert _verif_titles('MISRA_check') == ['MISRA check missing']
    assert _verif_titles('HIL_test') == ['HIL test missing']
    assert _verif_titles('unit_test') == ['Unit test missing']
