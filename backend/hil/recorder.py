"""Record HIL loop events: always to .hil/events.jsonl, and to agent-tracer when configured.

agent-tracer recording uses the token-protected external ingest API with the
session id from the environment (``AGENT_TRACER_SESSION`` by default), so the
PERF rule pack sees hil.plan, build.completed and hil.result in the session
trace. A tracer outage never breaks the loop: the local log still has every event.

Failures are reported once per cause, not once per event, and an HTTP refusal
names the environment variable to fix (the token's or the session's name, never
its value).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .config import State


class Recorder:
    def __init__(self, project, state: State, env=os.environ):
        cfg = project.config.get('tracer') or {}
        self.state = state
        self.url = (cfg.get('url') or env.get('AGENT_TRACER_URL') or '').rstrip('/')
        self.token_env = cfg.get('token_env', 'AGENT_TRACER_INGEST_TOKEN')
        self.session_env = cfg.get('session_env', 'AGENT_TRACER_SESSION')
        self.token = env.get(self.token_env)
        self.session = env.get(self.session_env)
        self._failures: dict[str, list[str]] = {}  # cause -> kinds of the events it lost, in order

    @property
    def warnings(self) -> list[str]:
        """One note per distinct failure cause, naming the events that were not recorded remotely."""
        return [f"agent-tracer recording failed for {', '.join(kinds)} ({cause}); "
                f"{'event' if len(kinds) == 1 else 'events'} kept in .hil/events.jsonl"
                for cause, kinds in self._failures.items()]

    def _cause(self, exc: Exception) -> str:
        if isinstance(exc, urllib.error.HTTPError):
            if exc.code in (401, 403):
                return f'HTTP {exc.code}: the server rejected the ingest token; check that {self.token_env} ' \
                       "matches the server's AGENT_TRACER_INGEST_TOKEN"
            if exc.code in (404, 409):
                return f'HTTP {exc.code}: no live agent-tracer session {self.session!r}; set {self.session_env} ' \
                       'to the id returned by POST /api/external/sessions'
            return f'HTTP {exc.code}: {exc.reason}'
        if isinstance(exc, urllib.error.URLError):
            return str(exc.reason)
        return str(exc)

    @property
    def remote(self) -> bool:
        return bool(self.url and self.token and self.session)

    def emit(self, kind: str, name: str, payload: dict) -> None:
        self.state.log_event(kind, name, payload)
        if not self.remote:
            return
        body = json.dumps({'kind': kind, 'name': name, 'payload': payload}, default=str).encode('utf-8')
        req = urllib.request.Request(f'{self.url}/api/external/sessions/{self.session}/events', data=body, method='POST',
                                     headers={'Content-Type': 'application/json', 'X-Tracer-Token': self.token})
        try:
            urllib.request.urlopen(req, timeout=5).close()
        except Exception as exc:  # noqa: BLE001 - recording must never break the loop
            kinds = self._failures.setdefault(self._cause(exc), [])
            if kind not in kinds:
                kinds.append(kind)
