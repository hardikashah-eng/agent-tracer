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
    config = {**DEFAULTS, **user}
    if not config.get('perf_manifest'):
        raise HilError('.hil.json needs "perf_manifest"', 2)
    return Project(root=root, config=config)


class State:
    """Jobs, cache and event log under .hil/."""

    def __init__(self, project: Project):
        self.dir = project.state_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file = self.dir / 'state.json'
        self.warnings: list[str] = []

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

    # The event log is append-only JSON Lines. A crash (or a full disk) in the
    # middle of an append can leave a last line with no newline. Appending
    # after it would glue the next event onto the fragment and lose both, so
    # the writer first ends the fragment and records a marker event; the reader
    # skips a torn last line and a fragment the writer marked, and still
    # refuses any other unreadable line. See docs/design/2026-12-22-hil-torn-event-log.md.
    TORN_KIND = 'hil.log.torn'

    def log_event(self, kind: str, name: str, payload: dict) -> dict:
        event = {'ts': time.time(), 'kind': kind, 'name': name, 'payload': payload}
        path = self.dir / 'events.jsonl'
        with path.open('a+b') as fh:
            prefix = b''
            if fh.seek(0, os.SEEK_END) > 0:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b'\n':
                    marker = {'ts': event['ts'], 'kind': self.TORN_KIND, 'name': 'events.jsonl',
                              'payload': {'note': 'the line before this one was cut off mid-write and is not an event'}}
                    prefix = b'\n' + json.dumps(marker).encode('utf-8') + b'\n'
            fh.write(prefix + (json.dumps(event, default=str) + '\n').encode('utf-8'))
        return event

    def events(self) -> list[dict]:
        """Every logged event, oldest first, skipping torn writes (noted in ``self.warnings``).

        Raises HilError for an unreadable line that is neither the last line nor
        one the writer marked as torn: that is corruption, not a crashed append.
        """
        path = self.dir / 'events.jsonl'
        if not path.exists():
            return []
        lines = [(n, line) for n, line in enumerate(path.read_text(encoding='utf-8', errors='replace').splitlines(), 1)
                 if line.strip()]
        out: list[dict] = []
        for i, (n, line) in enumerate(lines):
            try:
                event = json.loads(line)
            except ValueError as exc:
                nxt = lines[i + 1][1] if i + 1 < len(lines) else None
                if nxt is None or _is_torn_marker(nxt, self.TORN_KIND):
                    self.warnings.append(f'{path}:{n}: skipped a torn event line (an append was cut off)')
                    continue
                raise HilError(f'{path}:{n}: unreadable event line ({exc}); the event log is corrupt', 2) from exc
            if not isinstance(event, dict):
                raise HilError(f'{path}:{n}: event line is not a JSON object; the event log is corrupt', 2)
            out.append(event)
        return out


def _is_torn_marker(line: str, kind: str) -> bool:
    try:
        event = json.loads(line)
    except ValueError:
        return False
    return isinstance(event, dict) and event.get('kind') == kind
