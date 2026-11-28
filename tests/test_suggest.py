import json

import pytest
from fastapi.testclient import TestClient

from backend.advisor.judge import CallableJudge
from backend.hil import core
from backend.hil.__main__ import main as cli
from backend.hil.config import HilError, load_project
from backend.hil.mcp_server import handle
from backend.main import app
from backend.perf.suggest import (PLAYBOOK, remedy_confidence, record_remedy, suggest_for_diff, to_markdown,
                                  top_line)
from backend.perf.impact import PATTERNS
from tests.test_hil import BASE, change, repo, write_config  # noqa: F401  (fixture)

MANIFEST = {'tasks': [{'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1'], 'budgets': {'lat': 8.0}},
                      {'name': 'percep', 'paths': ['src/percep'], 'scenarios': ['p1'], 'budgets': {'lat': 30.0}}],
            'smoke_scenarios': ['smoke']}
PROFILE = {'tasks': {'brake': {'metrics': {'lat': 7.0}, 'functions': {'hot_fn': 0.4}},
                     'percep': {'metrics': {'lat': 25.0}, 'functions': {'preprocess': 0.2}}}}
DIFF = ('--- a/src/percep/pre.cu\n+++ b/src/percep/pre.cu\n@@ -1,2 +1,4 @@ void preprocess(Frame& f)\n'
        '+    float* h = new float[n];\n+    cudaMemcpy(h, f.dev, n, cudaMemcpyDeviceToHost);\n'
        '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,3 @@ void hot_fn(void)\n+    printf("x=%d", x);\n')


def test_playbook_covers_every_pattern_and_respects_guardrails():
    assert {p.id for p in PATTERNS} <= set(PLAYBOOK)
    for remedies in PLAYBOOK.values():
        for r in remedies:
            assert 0 <= r.residual <= 1 and r.how and r.tradeoff and r.verify
            text = (r.how + r.title).lower()
            assert 'budget' not in text and 'skip' not in text and 'drop frame' not in text


def test_suggestions_ranked_with_predicted_savings():
    result = suggest_for_diff(DIFF, MANIFEST, PROFILE)
    assert result['score'] > 0 and len(result['suggestions']) == 3
    first = result['suggestions'][0]
    assert first['remedies'][0]['saving'] >= first['remedies'][-1]['saving']
    best = [s['remedies'][0]['saving'] for s in result['suggestions']]
    assert best == sorted(best, reverse=True)
    for s in result['suggestions']:
        assert all(r['score_after'] <= s['score_before'] for r in s['remedies'])
    assert result['combined']['score_after'] < result['score']
    assert 'Predicted impact' in to_markdown(result) and 'Guardrails' in to_markdown(result)
    assert 'Run `hil suggest`' in top_line(result)
    assert suggest_for_diff('--- a/x.md\n+++ b/x.md\n+hi\n', MANIFEST, PROFILE)['suggestions'] == []


def test_profile_diff_targets_suggestions():
    result = suggest_for_diff(DIFF, MANIFEST, PROFILE, profile_diff=[{'function': 'hot_fn', 'delta_pct': 15.0}])
    assert result['suggestions'][0]['targeted'] and result['suggestions'][0]['task'] == 'brake'
    assert 'hot_fn +15.0%' in result['suggestions'][0]['target_reason']
    untargeted = suggest_for_diff(DIFF, MANIFEST, PROFILE, profile_diff=[{'function': 'hot_fn', 'delta_pct': 1.0}])
    assert not any(s['targeted'] for s in untargeted['suggestions'])


def test_remedy_confidence_reorders():
    assert remedy_confidence('ring_buffer', None) == 1.0
    cal = record_remedy(record_remedy(None, 'ring_buffer', applied=True), 'ring_buffer', confirmed=True)
    assert cal['remedies']['ring_buffer'] == {'applied': 1, 'confirmed': 1}
    trusted = {'remedies': {'object_pool': {'applied': 10, 'confirmed': 10}, 'preallocate_init': {'applied': 10, 'confirmed': 0},
                            'ring_buffer': {'applied': 10, 'confirmed': 0}}}
    heap = next(s for s in suggest_for_diff(DIFF, MANIFEST, PROFILE, trusted)['suggestions'] if s['pattern'] == 'heap_alloc')
    assert heap['remedies'][0]['id'] == 'object_pool'


def _setup(repo):
    write_config(repo, calibration=None, verify={'command': 'grep -q ring src/brake/torque.c'})
    change(repo, 'v.push_back(out);')
    return load_project(repo)


def test_hil_suggest_and_failure_summary(repo):
    project = _setup(repo)
    out = core.suggest(project)
    assert out['status'] == 'suggested' and out['suggestions'][0]['pattern'] == 'heap_alloc'
    assert 'compute_torque' in core.enclosing_functions(project, core.check(project)['diff'])['src/brake/torque.c']
    failed = core.run(project)
    assert failed['status'] == 'fail' and failed['suggestion'] and 'Suggestion' in failed['summary']
    targeted = core.suggest(project)
    assert targeted['suggestions'][0]['targeted'] or targeted['suggestions'][0]['target_reason'] is None


def _patch(old, new):
    return ('--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n@@ -1,6 +1,6 @@\n float compute_torque(float requested)\n {\n'
            f'     float out = requested;\n-    {old}\n+    {new}\n     return out;\n }}\n')


def test_llm_patches_are_verified(repo):
    project = _setup(repo)
    good = _patch('v.push_back(out);', 'ring[head] = out; head = (head + 1) % RING_LEN;')
    worse = _patch('v.push_back(out);', 'v.push_back(out); std::lock_guard<std::mutex> g(m);')
    broken = '--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n@@ -40,1 +40,1 @@\n-nothing here\n+x\n'
    reply = json.dumps({'patches': [{'remedy': 'ring_buffer', 'explanation': 'ring', 'diff': good},
                                    {'remedy': 'ring_buffer', 'explanation': 'worse', 'diff': worse},
                                    {'remedy': 'preallocate_init', 'explanation': 'broken', 'diff': broken},
                                    {'remedy': 'not_a_remedy', 'explanation': 'x', 'diff': good}]})
    prompts = []
    client = CallableJudge(lambda p: prompts.append(p) or reply)
    out = core.suggest(project, llm=True, client=client, max_patches=4)
    patches = out['suggestions'][0]['patches']
    assert len(patches) == 1 and patches[0]['remedy'] == 'ring_buffer' and patches[0]['verify']['ok']
    assert out['llm_patches_dropped'] == 2
    assert (repo / patches[0]['file']).exists()
    assert 'Never raise budgets' in prompts[0] and 'v.push_back(out);' in prompts[0]
    assert 'v.push_back(out);' in (repo / 'src/brake/torque.c').read_text()  # working tree untouched
    write_config(repo, calibration=None, verify={'command': 'false'})
    failing = core.suggest(load_project(repo), llm=True, client=client, max_patches=4)
    assert failing['suggestions'][0]['patches'] == [] and failing['llm_patches_dropped'] == 3
    garbage = core.suggest(load_project(repo), llm=True, client=CallableJudge(lambda p: 'no json'))
    assert garbage['suggestions'][0]['patches'] == []
    with pytest.raises(HilError):
        core.suggest(load_project(repo), llm=True)


def test_applied_remedy_is_confirmed_by_hil(repo):
    write_config(repo)
    change(repo, 'v.push_back(out);')
    project = load_project(repo)
    assert core.run(project)['status'] == 'fail'
    p = repo / 'src/brake/torque.c'
    p.write_text(p.read_text().replace('v.push_back(out);', 'std::lock_guard<std::mutex> g(m);'))
    recorded = core.suggest(project, applied='spsc_queue')
    assert recorded['status'] == 'recorded' and recorded['tasks'] == ['brake_10ms']
    assert core.run(project)['status'] == 'pass'
    cal = json.loads((repo / '.hil/calibration.json').read_text())
    assert cal['remedies']['spsc_queue'] == {'applied': 1, 'confirmed': 1}


def test_cli_mcp_and_api(repo, capsys, monkeypatch):
    _setup(repo)
    assert cli(['--cwd', str(repo), 'suggest']) == 0
    assert 'Best:' in capsys.readouterr().out
    assert cli(['--cwd', str(repo), 'suggest', '--format', 'md']) == 0
    assert '| Remedy |' in capsys.readouterr().out
    assert cli(['--cwd', str(repo), 'check']) == 0
    assert 'Suggestion' in capsys.readouterr().out
    monkeypatch.setenv('AGENT_HIL_PROJECT', str(repo))
    res = handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'hil_suggest', 'arguments': {}}})['result']
    assert not res['isError'] and 'Best:' in res['content'][0]['text']
    manifest, profile = repo / 'm.json', repo / 'p.json'
    manifest.write_text(json.dumps(MANIFEST))
    profile.write_text(json.dumps(PROFILE))
    monkeypatch.setenv('AGENT_TRACER_PERF_MANIFEST', str(manifest))
    monkeypatch.setenv('AGENT_TRACER_PERF_PROFILE', str(profile))
    with TestClient(app) as client:
        body = client.post('/api/hil/suggest', json={'diff': DIFF, 'profile_diff': [{'function': 'hot_fn', 'delta_pct': 9}]}).json()
        assert body['suggestions'][0]['targeted'] and body['combined']['score_after'] < body['score']
