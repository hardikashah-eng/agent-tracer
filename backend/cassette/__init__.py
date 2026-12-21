"""Record and replay model and tool responses (TRC-17).

    from backend.cassette import record, replay, tool

    @tool
    def search(query): ...

    with record('bad-run-42'):          # real calls, saved to ~/.agent-tracer/cassettes/bad-run-42.json
        run_agent()

    with replay('bad-run-42') as run:   # no model or tool is called; network is refused
        run_agent()
    print(run.report()['divergences'])

From the command line: `agent-tracer record -- python my_agent.py` and
`agent-tracer replay RUN_ID -- python my_agent.py`. See docs/REPLAY.md.
"""
from .core import (Cassette, NetworkBlocked, Record, ReplayMiss, ReplayedError, MISS_POLICIES, acall_tool, active,
                   call_tool, cassette_dir, default_stub, offline, patch_sdks, record, replay, request_diff, resolve,
                   span, tool, unpatch_sdks, wrap_client)
from .fingerprint import model_fingerprint, tool_fingerprint

__all__ = ['Cassette', 'MISS_POLICIES', 'NetworkBlocked', 'Record', 'ReplayMiss', 'ReplayedError', 'acall_tool',
           'active', 'call_tool', 'cassette_dir', 'default_stub', 'model_fingerprint', 'offline', 'patch_sdks',
           'record', 'replay', 'request_diff', 'resolve', 'span', 'tool', 'tool_fingerprint', 'unpatch_sdks',
           'wrap_client']
