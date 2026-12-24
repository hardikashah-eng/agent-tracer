"""Which debugger commands a session can honour.

External sessions (``POST /api/external/sessions``) are telemetry-only: their events arrive
through ``Tracer.emit``, which never waits at a breakpoint, and the server holds no task to
cancel. Pause, step, resume and cancel would answer 200 and change nothing, so the command route
refuses them with 409, as it already does for restored traces.
"""

TELEMETRY_ONLY = 'telemetry-only'
CONTROL_ACTIONS = frozenset({'pause', 'resume', 'step', 'cancel'})
TELEMETRY_ONLY_MESSAGE = ('External sessions are telemetry-only: pause, step, resume and cancel '
                          'need a cooperative in-process harness')


def is_telemetry_only(session):
    """True when the session's first event is the ``agent.connected`` that external sessions start with."""
    events = getattr(session, 'events', None) or []
    first = events[0] if events else None
    if not isinstance(first, dict) or first.get('kind') != 'agent.connected':
        return False
    payload = first.get('payload')
    return isinstance(payload, dict) and payload.get('mode') == TELEMETRY_ONLY


def command_refusal(session, action):
    """The 409 message for a debugger command this session cannot honour, else None."""
    if action in CONTROL_ACTIONS and is_telemetry_only(session):
        return TELEMETRY_ONLY_MESSAGE
    return None
