"""Stream a short sample run to a running agent-tracer server.

Run with AGENT_TRACER_INGEST_TOKEN set on both the API and client. The server URL comes
from AGENT_TRACER_URL (default http://127.0.0.1:8000), as for ``python -m backend.instrument``.
"""
import os
import time
from backend.external_client import TelemetryClient

DEFAULT_URL = 'http://127.0.0.1:8000'
AGENT = 'external-python-agent'


def emit_run(client, pause=1.0):
    """Emit one sample run on a connected ``client``.

    Every call it opens is closed (each ``*.before`` has its ``*.after`` with the same call id)
    and the run ends with ``agent.completed``, or ``agent.failed`` if an emit raises, so the
    session does not stay "running" with a model call in flight.
    """
    client.emit('agent.start', AGENT, {'task': 'Investigate failing tests'})
    try:
        client.emit('llm.before', 'planner', {'model': 'example-model', 'note': 'example telemetry only'},
                    call_id='planner-1')
        time.sleep(pause)
        client.emit('llm.after', 'planner', {'model': 'example-model', 'response': 'Run the test suite',
                                             'note': 'example telemetry only'}, call_id='planner-1')
        client.emit('tool.before', 'pytest', {'command': 'pytest -q'}, call_id='pytest-1')
        time.sleep(pause)
        client.emit('tool.after', 'pytest', {'exit_code': 1, 'summary': '1 failed'}, call_id='pytest-1')
        client.emit('error.detected', 'test-failure', {'suggestion': 'inspect failed assertion'})
    except Exception as exc:
        # Best effort: mark the run failed so it does not stay "running", then surface the original error.
        try:
            client.emit('agent.failed', AGENT, {'error': str(exc), 'error_type': type(exc).__name__})
        except Exception:
            pass
        raise
    client.emit('agent.completed', AGENT, {'answer': 'Found 1 failing test; inspect the failed assertion'})


def main():
    client = TelemetryClient(os.environ.get('AGENT_TRACER_URL') or DEFAULT_URL,
                             os.environ['AGENT_TRACER_INGEST_TOKEN'])
    sid = client.connect()
    print('Open http://localhost:5173/sidecar.html?session=' + sid)
    emit_run(client)


if __name__ == '__main__':
    main()
