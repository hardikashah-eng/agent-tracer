"""A session cut off by a server restart records why it ended, in its own timeline."""
from backend.storage import SQLiteStore
from backend.tracer import Tracer


def _restart(path):
    store = SQLiteStore(path)
    return store, Tracer(store)


def _cut_off_session(path):
    store = SQLiteStore(path)
    t = Tracer(store)
    s = t.create()
    s.status = 'running'
    t.emit(s, 'agent.start', 'example-agent', {'task': 'x'})
    llm = t.emit(s, 'llm.before', 'planner')
    t.emit(s, 'llm.after', 'planner', {'call_id': llm['call_id']})
    tool = t.emit(s, 'tool.before', 'search', {'parent_call_id': llm['call_id']})
    last_ts = s.events[-1]['ts']
    store.close()
    return s.id, tool, last_ts


def test_restart_appends_closing_events_for_open_calls_and_agent(tmp_path):
    path = tmp_path / 'traces.db'
    sid, tool, last_ts = _cut_off_session(path)
    store, restored = _restart(path)
    s = restored.sessions[sid]
    assert s.status == 'interrupted'
    tail = s.events[4:]
    assert [(e['kind'], e['name']) for e in tail] == [('tool.incomplete', 'search'), ('agent.interrupted', 'example-agent')]
    assert tail[0]['call_id'] == tool['call_id']
    assert tail[0]['parent_call_id'] == tool['parent_call_id']
    assert tail[1]['payload']['reason'] == 'server_restart'
    assert tail[1]['payload']['status_before_restart'] == 'running'
    # Stamped at the last recorded activity, so the flame chart keeps its scale.
    assert all(e['ts'] == last_ts for e in tail)
    assert [e['seq'] for e in s.events] == list(range(1, 7)) and s.seq == 6
    store.close()


def test_closing_events_are_persisted_and_added_once(tmp_path):
    path = tmp_path / 'traces.db'
    sid, _, _ = _cut_off_session(path)
    store, _ = _restart(path)
    store.close()
    store, again = _restart(path)
    kinds = [e['kind'] for e in again.sessions[sid].events]
    assert kinds.count('agent.interrupted') == 1 and kinds.count('tool.incomplete') == 1
    store.close()


def test_finished_sessions_are_untouched(tmp_path):
    path = tmp_path / 'traces.db'
    store = SQLiteStore(path)
    t = Tracer(store)
    s = t.create()
    t.emit(s, 'agent.start', 'a')
    t.emit(s, 'agent.completed', 'a')
    before = [dict(e) for e in s.events]
    store.close()
    store, restored = _restart(path)
    assert restored.sessions[s.id].events == before
    assert restored.sessions[s.id].status == 'completed'
    store.close()


def test_ambiguous_idless_completion_does_not_guess(tmp_path):
    path = tmp_path / 'traces.db'
    store = SQLiteStore(path)
    t = Tracer(store)
    s = t.create()
    t.emit(s, 'tool.before', 'search')
    t.emit(s, 'tool.before', 'search')
    t.emit(s, 'tool.after', 'search')  # two pending: the tracer cannot pair it
    store.close()
    store, restored = _restart(path)
    kinds = [e['kind'] for e in restored.sessions[s.id].events]
    assert 'tool.incomplete' not in kinds
    assert kinds[-1] == 'agent.interrupted'
    store.close()


def test_session_with_no_events_still_explains_itself(tmp_path):
    path = tmp_path / 'traces.db'
    store = SQLiteStore(path)
    s = Tracer(store).create()
    store.close()
    store, restored = _restart(path)
    events = restored.sessions[s.id].events
    assert [e['kind'] for e in events] == ['agent.interrupted']
    assert events[0]['payload']['status_before_restart'] == 'created'
    store.close()
