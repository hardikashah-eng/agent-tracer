"""Minimal standard-library telemetry client for an external Python agent."""
import json
import urllib.request

class TelemetryClient:
    def __init__(self, base_url, token):
        self.base_url = base_url.rstrip('/')
        self.token = token
        self.session_id = None
        self._tool_warned = False

    def _post(self, path, payload):
        data = json.dumps(payload).encode('utf-8')
        req = urllib.request.Request(self.base_url + path, data=data, headers={
            'Content-Type': 'application/json', 'X-Tracer-Token': self.token,
        }, method='POST')
        with urllib.request.urlopen(req, timeout=5) as response:
            return json.load(response)

    def connect(self, metadata=None):
        self.session_id = self._post('/api/external/sessions', {'metadata': metadata or {}})['id']
        return self.session_id

    def emit(self, kind, name, payload=None, *, call_id=None, parent_call_id=None):
        if not self.session_id:
            raise RuntimeError('Call connect() first')
        return self._post(f'/api/external/sessions/{self.session_id}/events', {
            'kind': kind, 'name': name, 'payload': payload or {},
            'call_id': call_id, 'parent_call_id': parent_call_id,
        })

    def tool(self, name, arguments, function, *, parent_call_id=None):
        """Record a live tool invocation; only call from your live harness, never replay."""
        import uuid
        cid = uuid.uuid4().hex
        self._emit_quietly('tool.before', name, {'arguments': arguments}, call_id=cid, parent_call_id=parent_call_id)
        try:
            result = function(**arguments)
        except Exception as exc:
            self._emit_quietly('tool.error', name, {'error': str(exc), 'error_type': type(exc).__name__, 'success': False}, call_id=cid)
            raise
        self._emit_quietly('tool.after', name, {'result': result, 'success': True}, call_id=cid)
        return result

    def _emit_quietly(self, kind, name, payload, **ids):
        """emit() for tool(): the tool's own outcome must not depend on the tracer being up.

        A tracer that is down, slow, rejects the token or answers garbage would otherwise stop
        the tool from running (tool.before), turn a tool that succeeded into an exception after
        its side effects (tool.after), or replace the tool's own exception (tool.error). The
        failure is logged once per client and the event is dropped (no buffer, no retry).
        Calling tool() before connect() is a usage error and still raises.
        """
        if not self.session_id:
            raise RuntimeError('Call connect() first')
        try:
            self.emit(kind, name, payload, **ids)
        except Exception as exc:  # recording must never break the traced program
            if not self._tool_warned:
                import logging
                logging.getLogger(__name__).warning('agent-tracer could not record %s for tool %r: %s', kind, name, exc)
                self._tool_warned = True
