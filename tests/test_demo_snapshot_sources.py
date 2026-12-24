"""The built-in demo agent attributes each prompt message to its own source.

Before the fix every reasoner snapshot stamped the system prompt, the user task and the
assistant turns with the name of the tool that had just run (``source: run_tests``), so the
Context Evolution Explorer, the provenance panel and the Goal & provenance tab showed the
system prompt as coming from a tool.
"""
import asyncio

import backend.agent as demo
from backend.tracer import Tracer


def run_demo(monkeypatch):
    async def no_wait(_seconds):
        return None

    tracer = Tracer()
    monkeypatch.setattr(demo, 'tracer', tracer)
    monkeypatch.setattr(demo.asyncio, 'sleep', no_wait)
    session = tracer.create()
    asyncio.run(demo.example_agent(session, 'Fix the failing test'))
    assert session.status == 'completed'
    return [e for e in session.events if e['kind'] == 'context.snapshot']


def test_non_tool_messages_are_not_attributed_to_a_tool(monkeypatch):
    snapshots = run_demo(monkeypatch)
    assert [s['name'] for s in snapshots] == ['planner', 'reasoner-1', 'reasoner-2', 'reasoner-3']
    for snap in snapshots:
        for m in snap['payload']['messages']:
            if m['role'] != 'tool':
                assert m['source'] is None and m['source_id'] is None, (snap['name'], m['id'], m['source'])


def test_tool_results_keep_their_own_tool_as_source(monkeypatch):
    last = run_demo(monkeypatch)[-1]['payload']['messages']
    tools = {m['id']: (m['source'], m['source_id']) for m in last if m['role'] == 'tool'}
    assert tools == {'tool-0': ('list_files', 'list_files'), 'tool-1': ('write_file', 'write_file'),
                     'tool-2': ('run_tests', 'run_tests')}


def test_same_message_keeps_one_source_across_snapshots(monkeypatch):
    seen = {}
    for snap in run_demo(monkeypatch):
        for m in snap['payload']['messages']:
            seen.setdefault(m['id'], set()).add(m['source'])
    assert all(len(sources) == 1 for sources in seen.values()), seen
