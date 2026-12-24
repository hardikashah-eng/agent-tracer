"""`combined` in HIL suggestions must name the remedy whose residual it scored.

When two suggestions for the same pattern rank different remedies first (calibration makes a
partial remedy win on one task and the full one win on another), the combined prediction keeps
the smallest residual per pattern. Before the fix it paired that residual with whichever remedy
id came last, so `combined['remedies']` could name `async_pinned` (residual 0.5) next to a
score that only `keep_on_device` (residual 0.0) reaches.
"""
from backend.perf.impact import score_edits
from backend.perf.manifest import load_perf_manifest
from backend.perf.suggest import PLAYBOOK, suggest_for_diff, suggest_for_edits
from backend.safety.extract import extract
from backend.safety.manifest import load_manifest

MANIFEST = {'tasks': [{'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1'], 'budgets': {}},
                      {'name': 'percep', 'paths': ['src/percep'], 'scenarios': ['p1'], 'budgets': {}}],
            'smoke_scenarios': ['smoke']}
PROFILE = {'tasks': {}}
# keep_on_device was applied once and never confirmed (confidence 0.67); async_pinned was confirmed
# both times it was applied (confidence 1.5).
CALIBRATION = {'remedies': {'keep_on_device': {'applied': 1, 'confirmed': 0},
                            'async_pinned': {'applied': 2, 'confirmed': 2}}}


def _copy(path):
    return f'--- a/{path}\n+++ b/{path}\n@@ -1,1 +1,2 @@\n+    cudaMemcpy(h, d, n, k);\n'


# Three copies in brake (keep_on_device ranks first there), one in percep (async_pinned ranks first).
DIFF = ''.join(_copy(f'src/brake/f{i}.cu') for i in range(3)) + _copy('src/percep/g0.cu')


def _residual(rid):
    return next(r.residual for rs in PLAYBOOK.values() for r in rs if r.id == rid)


def test_suggestions_for_the_same_pattern_disagree_on_the_top_remedy():
    result = suggest_for_diff(DIFF, MANIFEST, PROFILE, CALIBRATION)
    top = {(s['task'], s['remedies'][0]['id']) for s in result['suggestions']}
    assert top == {('brake', 'keep_on_device'), ('percep', 'async_pinned')}


def test_combined_names_the_remedy_it_scored():
    result = suggest_for_diff(DIFF, MANIFEST, PROFILE, CALIBRATION)
    combined = result['combined']
    assert combined['remedies'] == ['keep_on_device']
    edits = extract([{'seq': 1, 'kind': 'file.edit', 'name': 'diff', 'payload': {'diff': DIFF}}], load_manifest()).edits
    named = score_edits(edits, load_perf_manifest(MANIFEST), PROFILE, CALIBRATION,
                        weight_overrides={'host_device_sync': _residual(combined['remedies'][0])})
    assert combined['score_after'] == named['score']


def test_order_of_suggestions_does_not_change_the_named_remedy():
    edits = extract([{'seq': 1, 'kind': 'file.edit', 'name': 'diff', 'payload': {'diff': DIFF}}], load_manifest()).edits
    forward = suggest_for_edits(edits, MANIFEST, PROFILE, CALIBRATION)['combined']
    backward = suggest_for_edits(list(reversed(edits)), MANIFEST, PROFILE, CALIBRATION)['combined']
    assert forward['remedies'] == backward['remedies'] == ['keep_on_device']
    assert forward['score_after'] == backward['score_after']
