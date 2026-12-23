"""A run stopped while paused at a breakpoint or step must not keep reporting paused=True.

Before the fix, Tracer.checkpoint only cleared ``paused`` after a normal resume, so a
cancel at a breakpoint left ``paused=True`` beside ``status='cancelled'``: the UI kept
Step and Resume enabled (both then failed with 409) and diagnosis said "cancelled (paused)".
Runs with plain asyncio so it needs neither FastAPI nor pytest-asyncio.
"""
import asyncio

import backend.agent as agent_module
from backend.diagnosis import diagnose
from backend.tracer import Tracer


async def _cancel(task):
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def _wait_until(predicate, timeout=1.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError('condition not reached')
        await asyncio.sleep(0.005)


def test_sample_agent_cancelled_at_start_breakpoint_is_not_paused(monkeypatch):
    t = Tracer()
    monkeypatch.setattr(agent_module, 'tracer', t)

    async def run():
        s = t.create()
        s.breakpoints.append({'kind': 'agent.start', 'name': '*', 'enabled': True, '_temporary': True})
        s.task = asyncio.create_task(agent_module.example_agent(s, 'demo'))
        await _wait_until(lambda: s.paused)
        assert s.status == 'paused'
        await _cancel(s.task)
        return s

    s = asyncio.run(run())
    assert s.status == 'cancelled'
    assert s.events[-1]['kind'] == 'agent.cancelled'
    assert s.paused is False
    assert diagnose(s.events, s.status, s.paused)['paused'] is False


def test_cancel_while_paused_after_step_clears_paused():
    t = Tracer()

    async def run():
        s = t.create()
        s.breakpoints.append({'kind': 'tool.before', 'name': '*'})

        async def work():
            await t.checkpoint(s, 'tool.before', 'read_file', {'path': 'a'})
            await t.checkpoint(s, 'llm.before', 'model')

        task = asyncio.create_task(work())
        await _wait_until(lambda: s.paused)
        t.command(s, 'step')
        await _wait_until(lambda: s.paused and s.events[-1]['payload'].get('reason') == 'step')
        await _cancel(task)
        return s

    s = asyncio.run(run())
    assert s.paused is False
    assert s.status != 'paused'
    assert s.events[-1]['kind'] == 'debug.paused'  # no debug.resumed for a run that never resumed


def test_resume_after_pause_still_emits_resumed():
    t = Tracer()

    async def run():
        s = t.create()
        s.breakpoints.append({'kind': 'tool.before', 'name': '*'})

        async def work():
            await t.checkpoint(s, 'tool.before', 'read_file')
            t.emit(s, 'tool.after', 'read_file', {'result': 'ok'})

        task = asyncio.create_task(work())
        await _wait_until(lambda: s.paused)
        t.command(s, 'resume')
        await task
        return s

    s = asyncio.run(run())
    assert s.paused is False
    assert s.status == 'running'
    assert [e['kind'] for e in s.events][-3:] == ['debug.paused', 'debug.resumed', 'tool.after']
