"""Configuration and on-disk state for the agent HIL loop.

Config lives in the project being edited, in ``.hil.json`` (or the path in
``AGENT_HIL_CONFIG``). Paths in it are relative to the project root.

    {
      "perf_manifest": "perf/manifest.json",
      "profile": "perf/baseline-profile.json",
      "calibration": ".hil/calibration.json",
      "base_ref": "origin/main",
      "build": {"command": "bazel build --config=orin //app:image", "artifact": "bazel-bin/app/image.tar"},
      "runner": {"type": "http", "url": "https://hil-farm.example/api", "token_env": "HIL_FARM_TOKEN"},
      "budget": {"jobs_per_session": 4},
      "retries": 2, "poll_seconds": 30, "timeout_minutes": 120,
      "tracer": {"url": "http://localhost:8000", "token_env": "AGENT_TRACER_INGEST_TOKEN", "session_env": "AGENT_TRACER_SESSION"}
    }

State lives in ``.hil/`` next to the config: jobs, a result cache keyed by
build and scenarios, and an append-only event log the hooks read.
"""
from __future__ import annotations

import copy
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULTS = {
    'base_ref': 'origin/main',
    'build': {},
    'runner': {'type': 'mock'},
    'budget': {'jobs_per_session': 4},
    'retries': 2,
    'poll_seconds': 30,
    'timeout_minutes': 120,
    'tracer': {},
}


class HilError(Exception):
    """A user-facing failure with an exit code."""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


@dataclass
class Project:
    root: Path
    config: dict

    @property
    def state_dir(self) -> Path:
        return self.root / '.hil'

    def path(self, value: str | None) -> Path | None:
        if not value:
            return None
        p = Path(value)
        return p if p.is_absolute() else self.root / p


def find_root(start: Path) -> Path:
    for d in [start, *start.parents]:
        if (d / '.hil.json').exists() or (d / '.git').exists():
            return d
    return start


def merge_defaults(defaults: dict, user: dict) -> dict:
    """Overlay ``user`` on ``defaults``, merging dict-valued defaults key by key.

    A partial section such as ``"budget": {}`` keeps the default
    ``jobs_per_session`` instead of dropping it (which core.run reads as no
    limit). An explicit value, including ``null``, still wins. The result
    shares no nested objects with ``defaults``, so callers can't mutate it.
    """
    merged = copy.deepcopy(defaults)
    for key, value in user.items():
        base = merged.get(key)
        if isinstance(base, dict) and isinstance(value, dict):
            merged[key] = merge_defaults(base, value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def load_project(cwd: str | Path | None = None, env=os.environ) -> Project:
    explicit = env.get('AGENT_HIL_CONFIG')
    root = find_root(Path(cwd or os.getcwd()).resolve())
    path = Path(explicit) if explicit else root / '.hil.json'
    if explicit:
        root = path.resolve().parent
    if not path.exists():
        raise HilError(f'No HIL config at {path}; create .hil.json (see docs/HIL_AGENT_LOOP.md).', 2)
    try:
        user = json.loads(path.read_text(encoding='utf-8'))
    except ValueError as exc:
        raise HilError(f'Invalid {path}: {exc}', 2) from exc
    if not isinstance(user, dict):
        raise HilError(f'Invalid {path}: expected a JSON object', 2)
    config = merge_defaults(DEFAULTS, user)
    if not config.get('perf_manifest'):
        raise HilError('.hil.json needs "perf_manifest"', 2)
    return Project(root=root, config=config)


class State:
    """Jobs, cache and event log under .hil/."""

    def __init__(self, project: Project):
        self.dir = project.state_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file = self.dir / 'state.json'

    def load(self) -> dict:
        if self.file.exists():
            return json.loads(self.file.read_text(encoding='utf-8'))
        return {'jobs': {}, 'cache': {}, 'jobs_used': 0}

    def save(self, data: dict) -> None:
        tmp = self.file.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding='utf-8')
        tmp.replace(self.file)

    def job_dir(self, job_id: str) -> Path:
        d = self.dir / 'jobs' / job_id.replace('/', '_')
        d.mkdir(parents=True, exist_ok=True)
        return d

    def log_event(self, kind: str, name: str, payload: dict) -> dict:
        event = {'ts': time.time(), 'kind': kind, 'name': name, 'payload': payload}
        with (self.dir / 'events.jsonl').open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(event, default=str) + '\n')
        return event

    def events(self) -> list[dict]:
        path = self.dir / 'events.jsonl'
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
