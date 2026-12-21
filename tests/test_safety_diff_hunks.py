"""parse_diff reads hunk bodies by the @@ line counts, so ``--- x`` / ``+++ x`` content lines stay content.

No FastAPI import: runs where only the safety pack's own dependencies are installed.
"""
from backend.safety import check_session, load_manifest, parse_diff

MANIFEST = load_manifest({'components': [
    {'name': 'brake', 'asil': 'B', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']},
]})


def test_removed_double_dash_comment_line_is_kept():
    # Ada/SQL/Lua/Haskell comments start with "--", so removing one at column 0 gives "--- ...".
    diff = ('--- a/src/brake/clamp.adb\n+++ b/src/brake/clamp.adb\n@@ -3,3 +3,2 @@\n'
            '    Out := Clamp (Req);\n--- SWR-7 clamp\n    return Out;\n')
    assert parse_diff(diff) == {'src/brake/clamp.adb': ([], ['-- SWR-7 clamp'])}


def test_added_double_plus_line_is_not_a_file_header():
    diff = ('--- a/tests/brake/test_clamp.hs\n+++ b/tests/brake/test_clamp.hs\n@@ -1,2 +1,2 @@\n'
            ' msg = "clamp"\n+++ " ok"\n-  assert (clamp 9 == 5)\n')
    assert parse_diff(diff) == {'tests/brake/test_clamp.hs': (['++ " ok"'], ['  assert (clamp 9 == 5)'])}


def test_hunk_counts_default_to_one_when_omitted():
    diff = '--- a/src/brake/q.sql\n+++ b/src/brake/q.sql\n@@ -5 +5 @@\n--- old note\n+++ new note\n'
    assert parse_diff(diff) == {'src/brake/q.sql': (['++ new note'], ['-- old note'])}


def test_no_newline_marker_and_next_file_header():
    diff = ('--- a/src/brake/a.lua\n+++ b/src/brake/a.lua\n@@ -1 +1 @@\n-x = 1\n\\ No newline at end of file\n'
            '+x = 2\n\\ No newline at end of file\n'
            'diff --git a/src/brake/b.lua b/src/brake/b.lua\n--- a/src/brake/b.lua\n+++ b/src/brake/b.lua\n'
            '@@ -1,2 +1,1 @@\n--- gone\n keep\n')
    assert parse_diff(diff) == {'src/brake/a.lua': (['x = 2'], ['x = 1']),
                                'src/brake/b.lua': ([], ['-- gone'])}


def test_exactly_finished_hunk_then_next_hunk_of_same_file():
    diff = ('--- a/src/brake/c.adb\n+++ b/src/brake/c.adb\n@@ -1,1 +1,1 @@\n--- a\n+++ b\n'
            '@@ -9,1 +9,1 @@\n-y\n+z\n')
    assert parse_diff(diff) == {'src/brake/c.adb': (['++ b', 'z'], ['-- a', 'y'])}


def test_overcounted_hunk_does_not_swallow_next_file_headers():
    # Hand-written diffs often claim more lines than they carry; the next file must still be found.
    diff = ('--- a/src/brake/one.c\n+++ b/src/brake/one.c\n@@ -1,5 +1,5 @@\n-a\n+b\n'
            '--- a/src/brake/two.c\n+++ b/src/brake/two.c\n@@ -1 +1 @@\n-c\n+d\n')
    assert parse_diff(diff) == {'src/brake/one.c': (['b'], ['a']), 'src/brake/two.c': (['d'], ['c'])}


def test_unnumbered_diffs_still_parse():
    diff = '--- a/src/brake/t.c\n+++ b/src/brake/t.c\n-    out = req;\n+    out = clamp(req);\n'
    assert parse_diff(diff) == {'src/brake/t.c': (['    out = clamp(req);'], ['    out = req;'])}


def test_apply_patch_section_keeps_double_dash_lines():
    patch = ('*** Begin Patch\n*** Update File: src/brake/a.lua\n@@\n--- SWR-7\n+-- SWR-8\n+++ y\n*** End Patch\n')
    assert parse_diff(patch) == {'src/brake/a.lua': (['-- SWR-8', '++ y'], ['-- SWR-7'])}


def test_removed_assertion_after_plus_plus_line_is_still_flagged():
    # On main the "++ " line opened a phantom file and the removed assertion was charged to it.
    diff = ('--- a/tests/brake/test_clamp.hs\n+++ b/tests/brake/test_clamp.hs\n@@ -1,2 +1,2 @@\n'
            ' msg = "clamp"\n+++ " ok"\n-  assert (clamp 9 == 5)\n')
    events = [
        {'seq': 1, 'kind': 'agent.start', 'name': 'agent', 'payload': {
            'goal': {'id': 'g', 'text': 'SWR-1: fix clamp'}, 'initiator': 'alice', 'model': 'm', 'harness': 'h'}},
        {'seq': 2, 'kind': 'file.edit', 'name': 'apply_patch', 'payload': {'diff': diff}},
    ]
    report = check_session({'id': 't', 'events': events}, MANIFEST)
    paths = {e['path'] for e in report['edits']}
    assert paths == {'tests/brake/test_clamp.hs'}
    assert any(f['rule'] == 'TAMPER-003' and f['title'] == 'Assertions removed from tests'
               for f in report['findings'])
