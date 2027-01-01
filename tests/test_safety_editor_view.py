"""A text-editor tool's read-only ``view`` call is not a file edit (no FastAPI needed).

Anthropic's text editor tool (``str_replace_based_edit_tool``, formerly ``str_replace_editor``)
and OpenHands use one tool name for viewing and changing files. Before the fix, ``view`` was
inferred as an overwrite of the file, so looking at a safety-relevant file after review made
the review and every verification stale, and a read-only session was reported as changing code.
"""
from backend.safety import check_session, load_manifest
from backend.safety.extract import extract

MANIFEST = load_manifest({'components': [
    {'name': 'brake', 'asil': 'B', 'paths': ['src/brake'], 'test_paths': ['tests/brake/*']},
]})
EDITOR = 'str_replace_based_edit_tool'


class Session:
    def __init__(self):
        self.events = []
        self.emit('agent.start', 'agent', {'goal': {'id': 'g1', 'text': 'SWR-1: fix clamp'}, 'initiator': 'alice',
                                           'model': 'm', 'harness': 'h'})

    def emit(self, kind, name, payload, call_id=None):
        self.events.append({'seq': len(self.events) + 1, 'kind': kind, 'name': name, 'call_id': call_id,
                            'payload': payload})
        return self

    def tool(self, name, arguments, result='ok'):
        cid = f'c{len(self.events) + 1}'
        self.emit('tool.before', name, {'arguments': arguments}, cid)
        return self.emit('tool.after', name, {'result': result, 'exit_code': 0}, cid)

    def verified_change(self):
        """An edit and test edit through the editor tool, then explicit passing verification and review."""
        self.tool(EDITOR, {'command': 'str_replace', 'path': 'src/brake/torque.c',
                           'old_str': 'out = req;', 'new_str': 'out = clamp(req);'})
        self.tool(EDITOR, {'command': 'insert', 'path': 'tests/brake/test_torque.cpp', 'insert_line': 3,
                           'new_str': 'EXPECT_EQ(clamp(9), 5);'})
        for vtype in ('unit_test', 'static_analysis'):
            self.emit('verification.result', vtype, {'type': vtype, 'passed': True, 'tool': vtype, 'qualified': True,
                                                     'coverage': {'statement': 100, 'branch': 100}})
        return self.emit('review.completed', 'review', {'reviewer': 'bob', 'approved': True})

    def check(self):
        return check_session({'id': 's', 'events': self.events}, MANIFEST)


def test_view_after_review_does_not_make_review_or_verification_stale():
    session = Session().verified_change()
    assert session.check()['verdict'] == 'pass'
    session.tool(EDITOR, {'command': 'view', 'path': 'src/brake/torque.c'}, result='1: out = clamp(req);')
    report = session.check()
    assert report['verdict'] == 'pass', report['findings']
    assert [e.path for e in extract(session.events, MANIFEST).edits] == ['src/brake/torque.c',
                                                                         'tests/brake/test_torque.cpp']


def test_read_only_session_reports_no_code_changes():
    session = Session()
    session.tool(EDITOR, {'command': 'view', 'path': 'src/brake/torque.c'})
    session.tool('str_replace_editor', {'command': 'view', 'path': 'src/brake', 'view_range': [1, 40]})
    session.tool(EDITOR, {'command': ' View ', 'path': 'tests/brake/test_torque.cpp'})
    assert extract(session.events, MANIFEST).edits == []
    assert session.check()['verdict'] == 'no_code_changes'


def test_editor_write_commands_are_still_edits():
    session = Session()
    session.tool(EDITOR, {'command': 'create', 'path': 'src/brake/new.c', 'file_text': 'int a;\nint b;\n'})
    session.tool(EDITOR, {'command': 'str_replace', 'path': 'src/brake/torque.c', 'old_str': 'a', 'new_str': 'b'})
    session.tool(EDITOR, {'command': 'insert', 'path': 'src/brake/torque.c', 'insert_line': 1, 'new_str': 'c'})
    session.tool(EDITOR, {'command': 'undo_edit', 'path': 'src/brake/torque.c'})
    edits = extract(session.events, MANIFEST).edits
    assert [(e.path, e.added, e.removed) for e in edits] == [
        ('src/brake/new.c', ['int a;', 'int b;'], None),
        ('src/brake/torque.c', ['b'], ['a']),
        ('src/brake/torque.c', ['c'], []),
        ('src/brake/torque.c', [], None),  # undo changes the file; its new content is unknown
    ]
    assert all(e.source == 'inferred' and e.asil == 'B' for e in edits)


def test_shell_verification_is_unaffected():
    session = Session()
    session.tool(EDITOR, {'command': 'str_replace', 'path': 'src/brake/torque.c', 'old_str': 'a', 'new_str': 'b'})
    session.tool('bash', {'command': 'pytest -q tests/brake'})
    facts = extract(session.events, MANIFEST)
    assert [(v.type, v.passed, v.source) for v in facts.verifications] == [('unit_test', True, 'inferred')]
