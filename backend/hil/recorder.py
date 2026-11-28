"""Record HIL loop events: always to .hil/events.jsonl, and to agent-tracer when configured.

agent-tracer recording uses the token-protected external ingest API with the
session id from the environment (``AGENT_TRACER_SESSION`` by default), so the
PERF rule pack sees hil.plan, build.completed and hil.result in the session
trace. A tracer outage never breaks the loop: the local log still has every event.
"""
from __future__ import annotations

import json
import os
import urllib.request

from .config import State


class Recorder:
    def __init__(self, project, state: State, env=os.environ):
        cfg = project.config.get('tracer') or {}
        self.state = state
        self.url = (cfg.get('url') or env.get('AGENT_TRACER_URL') or '').rstrip('/')
        self.token = env.get(cfg.get('token_env', 'AGENT_TRACER_INGEST_TOKEN'))
        self.session = env.get(cfg.get('session_env', 'AGENT_TRACER_SESSION'))
        self.warnings: list[str] = []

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
            self.warnings.append(f'agent-tracer recording failed ({exc}); event kept in .hil/events.jsonl')
