"""Whether a session can ever stop at a breakpoint that is added now.

Breakpoints only fire in ``Tracer.checkpoint``, which a cooperative in-process harness calls while
it runs. ``POST /api/sessions/{id}/breakpoints`` used to answer 200 for sessions where that can
never happen, so the breakpoint showed up in the list and silently never fired:

- restored traces are read-only (the command route already refuses them), and adding one also
  rewrote the stored trace;
- external sessions are telemetry-only: their events arrive through ``Tracer.emit``, which never
  waits;
- finished sessions (completed, failed, cancelled, interrupted, including analysis sessions) run
  no more checkpoints.
"""
from .tracer import TERMINAL

TELEMETRY_ONLY_MESSAGE = ('External sessions are telemetry-only: breakpoints need a cooperative '
                          'in-process harness')
RESTORED_MESSAGE = 'Restored traces are read-only; start a new run'
FINISHED_MESSAGE = 'Session already finished'


def _telemetry_only(session):
    """True when the first event is the ``agent.connected`` that ``create_external`` emits."""
    events = getattr(session, 'events', None) or []
    first = events[0] if events else None
    if not isinstance(first, dict) or first.get('kind') != 'agent.connected':
        return False
    payload = first.get('payload')
    return isinstance(payload, dict) and payload.get('mode') == 'telemetry-only'


def breakpoint_refusal(session):
    """The 409 message when a breakpoint added to this session could never fire, else None."""
    if getattr(session, 'restored', False):
        return RESTORED_MESSAGE
    if _telemetry_only(session):
        return TELEMETRY_ONLY_MESSAGE
    if getattr(session, 'status', None) in TERMINAL:
        return FINISHED_MESSAGE
    return None
