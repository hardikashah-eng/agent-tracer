"""The HIL event log (.hil/events.jsonl) survives a torn append.

A crash or a full disk mid-append leaves a last line with no newline. Before
this fix, every later State.events() raised, and the next log_event glued its
event onto the fragment so that event was lost too.
"""
import json

import pytest

from backend.hil.config import DEFAULTS, HilError, Project, State
from backend.hil.recorder import Recorder

TORN = '{"ts": 1.0, "kind": "hil.res'


@pytest.fixture
def state(tmp_path):
    return State(Project(root=tmp_path, config=dict(DEFAULTS, perf_manifest='perf.json')))


def log_path(state):
    return state.dir / 'events.jsonl'


def test_clean_log_is_plain_json_lines(state):
    state.log_event('hil.plan', 'plan', {'tier': 'smoke'})
    state.log_event('hil.result', 'job', {'ok': True})
    lines = log_path(state).read_text(encoding='utf-8').splitlines()
    assert [json.loads(line)['kind'] for line in lines] == ['hil.plan', 'hil.result']
    assert log_path(state).read_bytes().endswith(b'\n')
    assert [e['kind'] for e in state.events()] == ['hil.plan', 'hil.result'] and state.warnings == []


def test_torn_last_line_is_skipped_with_a_warning(state):
    state.log_event('hil.plan', 'plan', {})
    with log_path(state).open('a', encoding='utf-8') as fh:
        fh.write(TORN)
    assert [e['kind'] for e in state.events()] == ['hil.plan']
    assert len(state.warnings) == 1 and 'torn' in state.warnings[0] and ':2:' in state.warnings[0]


def test_append_after_torn_line_keeps_the_new_event(state):
    state.log_event('hil.plan', 'plan', {})
    with log_path(state).open('a', encoding='utf-8') as fh:
        fh.write(TORN)
    state.log_event('hil.result', 'job', {'ok': True})
    # Raw readers (jq, tests, other tools) see the new event on its own line.
    last = json.loads(log_path(state).read_text(encoding='utf-8').splitlines()[-1])
    assert last['kind'] == 'hil.result' and last['payload'] == {'ok': True}
    kinds = [e['kind'] for e in state.events()]
    assert kinds == ['hil.plan', State.TORN_KIND, 'hil.result']
    assert len(state.warnings) == 1


def test_recorder_after_a_crash_still_records(state, tmp_path):
    with log_path(state).open('a', encoding='utf-8') as fh:
        fh.write(TORN)
    project = Project(root=tmp_path, config=dict(DEFAULTS, perf_manifest='perf.json'))
    rec = Recorder(project, state, env={})
    rec.emit('build.completed', 'build', {'build_id': 'tree-abc'})
    rec.emit('hil.result', 'job', {'status': 'pass'})
    assert [e['kind'] for e in state.events() if e['kind'] != State.TORN_KIND] == ['build.completed', 'hil.result']


def test_unmarked_bad_line_in_the_middle_is_an_error(state):
    state.log_event('hil.plan', 'plan', {})
    with log_path(state).open('a', encoding='utf-8') as fh:
        fh.write('not json\n')  # a whole bad line, not a cut-off append
    state.log_event('hil.result', 'job', {})
    assert State.TORN_KIND not in log_path(state).read_text(encoding='utf-8')
    with pytest.raises(HilError, match=r':2: unreadable event line'):
        state.events()


def test_non_object_line_is_an_error(state):
    log_path(state).write_text('[1, 2]\n', encoding='utf-8')
    with pytest.raises(HilError, match='not a JSON object'):
        state.events()


def test_two_crashes_in_a_row(state):
    for _ in range(2):
        with log_path(state).open('a', encoding='utf-8') as fh:
            fh.write(TORN)
        state.log_event('hil.result', 'job', {})
    events = state.events()
    assert [e['kind'] for e in events] == [State.TORN_KIND, 'hil.result', State.TORN_KIND, 'hil.result']
    assert len(state.warnings) == 2
