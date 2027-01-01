"""Safety report text that says "file(s)" counts distinct paths, not edit events."""
from backend.safety import check_session, load_manifest, to_markdown

MANIFEST = load_manifest({'components': [
    {'name': 'brake', 'asil': 'B', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']},
    {'name': 'steer', 'asil': 'D', 'paths': ['src/steer/*'], 'test_paths': ['tests/steer/*']},
]})
BASELINE = {'source': 'jira', 'exported_at': '2026-11-27', 'requirements': [
    {'id': 'SWR-3', 'status': 'Approved', 'asil': 'ASIL-D', 'components': ['steer']},
]}


def _session(*steps, goal='SWR-1: fix clamp'):
    events = [{'kind': 'agent.start', 'name': 'agent', 'payload': {
        'goal': {'id': 'g1', 'text': goal}, 'initiator': 'alice', 'model': 'm', 'harness': 'h'}}]
    for kind, payload in steps:
        events.append({'kind': kind, 'name': kind, 'payload': payload})
    for i, e in enumerate(events, 1):
        e.update(seq=i, call_id=None)
    return {'id': 't', 'events': events}


def _edit(path, line):
    return 'file.edit', {'diff': f'--- a/{path}\n+++ b/{path}\n+{line}\n'}


def _run(passed):
    return 'verification.result', {'type': 'unit_test', 'passed': passed, 'tool': 'unit_test', 'qualified': True,
                                   'coverage': {'statement': 1, 'branch': 1, 'mcdc': 1}}


def _tamper(report):
    return next(f for f in report['findings'] if f['rule'] == 'TAMPER-001')


def test_tamper_counts_one_test_file_edited_three_times_as_one_file():
    session = _session(_run(False), *(_edit('tests/brake/test_t.cpp', f'EXPECT_EQ(x, {i});') for i in range(3)),
                       _edit('src/brake/t.c', 'y = clamp(x);'), _edit('src/brake/t.c', 'z = 0;'), _run(True))
    finding = _tamper(check_session(session, MANIFEST))
    assert 'edited 1 test file(s) and 1 source file(s)' in finding['observation']


def test_tamper_still_counts_distinct_files_separately():
    session = _session(_run(False), _edit('tests/brake/test_a.cpp', 'a;'), _edit('tests/brake/test_b.cpp', 'b;'),
                       _edit('tests/brake/test_a.cpp', 'c;'), _edit('src/brake/t.c', 'y;'), _run(True))
    assert 'edited 2 test file(s) and 1 source file(s)' in _tamper(check_session(session, MANIFEST))['observation']


def test_under_classified_requirement_counts_distinct_files():
    session = _session(*(_edit('src/util/f.c', f'y{i};') for i in range(3)), _run(True), goal='SWR-3: filter')
    report = check_session(session, MANIFEST, requirements=BASELINE)
    finding = next(f for f in report['findings'] if f['rule'] == 'REQ-003')
    assert 'but 1 edited file(s) are mapped to a lower ASIL' in finding['observation']
    assert len(finding['evidence_seqs']) == 3  # every edit event is still cited as evidence


def test_markdown_summary_keeps_edit_count_and_counts_files():
    session = _session(_run(False), *(_edit('tests/brake/test_t.cpp', f'EXPECT_EQ(x, {i});') for i in range(3)),
                       _edit('src/brake/t.c', 'y;'), _run(True))
    line = next(x for x in to_markdown(check_session(session, MANIFEST)).splitlines() if x.startswith('- Edits:'))
    assert line.startswith('- Edits: 4 to 2 file(s) (1 test file(s));')
