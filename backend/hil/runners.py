"""HIL runner backends: the farm's HTTP API, and a mock farm for trying the loop without hardware.

Every runner returns job status as::

    {"status": "queued" | "running" | "done" | "failed" | "cancelled",
     "result": {...hil.result payload...},          # when done
     "error": "...", "infra_error": true | false}    # when failed

``infra_error`` separates rig problems (flashing, timeouts, rig offline), which
are retried on another rig, from real failures. Only measurements count as a
pass or fail of the change.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import HilError


class HttpRunner:
    """Client for a HIL farm implementing docs/HIL_RUNNER_MCP.md over HTTP."""

    def __init__(self, cfg: dict, env=os.environ):
        if not cfg.get('url'):
            raise HilError('runner.url is required for the http runner', 2)
        self.url = cfg['url'].rstrip('/')
        self.token = env.get(cfg.get('token_env', 'HIL_FARM_TOKEN'))
        self.timeout = cfg.get('timeout_seconds', 30)

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode('utf-8') if body is not None else None
        headers = {'Content-Type': 'application/json'}
        if self.token:
            headers['Authorization'] = f'Bearer {self.token}'
        req = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode('utf-8', 'replace')[:300]
            if exc.code == 429 or 'budget_exhausted' in detail:
                raise HilError(f'HIL farm refused the job: {detail}', 3) from exc
            raise HilError(f'HIL farm returned {exc.code}: {detail}', 5) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise HilError(f'HIL farm unreachable: {exc}', 5) from exc
        try:
            answer = json.loads(raw)
        except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError both subclass ValueError
            snippet = raw[:200].decode('utf-8', 'replace')
            raise HilError(f'HIL farm answered {method} {path} with something that is not JSON: {snippet!r}', 5) from exc
        if not isinstance(answer, dict):
            raise HilError(f'HIL farm answered {method} {path} with JSON {type(answer).__name__}, expected an object', 5)
        return answer

    @staticmethod
    def _job_path(job_id: str) -> str:
        return '/jobs/' + urllib.parse.quote(str(job_id), safe='')

    def submit(self, request: dict) -> str:
        job_id = self._call('POST', '/jobs', request).get('job_id')
        if not isinstance(job_id, str) or not job_id:
            raise HilError(f'HIL farm accepted the job but returned no usable job_id (got {job_id!r})', 5)
        return job_id

    def status(self, job_id: str) -> dict:
        return self._call('GET', self._job_path(job_id))

    def cancel(self, job_id: str) -> bool:
        return bool(self._call('POST', self._job_path(job_id) + '/cancel', {}).get('cancelled'))


class MockRunner:
    """A deterministic stand-in farm.

    Config::

        {"type": "mock", "polls_until_done": 1, "infra_failures": 0,
         "tasks": {"brake_10ms": {"latency_p99_ms": {"baseline": 7.0, "sd": 0.03}}},
         "effects": {"heap_alloc": 0.04, "host_device_sync": 0.09},
         "functions": {"brake_10ms": "compute_torque"}}

    Each impact flag on a task worsens its metrics by the configured fraction,
    so the loop behaves like a real farm: risky changes regress, clean ones pass.
    The first ``infra_failures`` jobs fail with a rig error, to exercise retries.
    """

    def __init__(self, cfg: dict, state_dir: Path):
        self.cfg = cfg
        self.dir = Path(state_dir) / 'mock-farm'
        self.dir.mkdir(parents=True, exist_ok=True)

    def _file(self, job_id: str) -> Path:
        return self.dir / f'{job_id}.json'

    def submit(self, request: dict) -> str:
        count = len(list(self.dir.glob('*.json')))
        job_id = f"mock-{count + 1:04d}-{hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()[:6]}"
        self._file(job_id).write_text(json.dumps({'request': request, 'polls': 0, 'index': count}), encoding='utf-8')
        return job_id

    def status(self, job_id: str) -> dict:
        path = self._file(job_id)
        if not path.exists():
            raise HilError(f'Unknown job {job_id}', 2)
        job = json.loads(path.read_text(encoding='utf-8'))
        if job.get('cancelled'):
            return {'status': 'cancelled'}
        job['polls'] += 1
        path.write_text(json.dumps(job), encoding='utf-8')
        if job['polls'] < self.cfg.get('polls_until_done', 1):
            return {'status': 'running' if job['polls'] > 0 else 'queued'}
        if job['index'] < self.cfg.get('infra_failures', 0):
            return {'status': 'failed', 'infra_error': True, 'error': 'rig orin-x-rig-01: flashing timed out'}
        return {'status': 'done', 'result': self._result(job['request'])}

    def cancel(self, job_id: str) -> bool:
        path = self._file(job_id)
        if not path.exists():
            return False
        job = json.loads(path.read_text(encoding='utf-8'))
        job['cancelled'] = True
        path.write_text(json.dumps(job), encoding='utf-8')
        return True

    def _result(self, request: dict) -> dict:
        rng = random.Random(request.get('build', ''))
        reps = int(request.get('repetitions') or 5)
        flags = request.get('mock_flags') or {}
        effects = self.cfg.get('effects', {})
        metrics, profile_diff = {}, []
        for task, task_metrics in (self.cfg.get('tasks') or {}).items():
            effect = sum(effects.get(f, 0.0) for f in flags.get(task, []))
            metrics[task] = {}
            for metric, spec in task_metrics.items():
                base, sd = float(spec.get('baseline', 1.0)), float(spec.get('sd', 0.01))
                metrics[task][metric] = {
                    'baseline': [round(rng.gauss(base, sd), 4) for _ in range(reps)],
                    'candidate': [round(rng.gauss(base * (1 + effect), sd), 4) for _ in range(reps)]}
            if effect:
                profile_diff.append({'task': task, 'function': (self.cfg.get('functions') or {}).get(task, 'changed code'),
                                     'delta_pct': round(effect * 400, 1)})
        return {'rig': 'mock-orin-x-01', 'hardware': self.cfg.get('hardware', 'orin-x'), 'build': request.get('build'),
                'baseline_build': request.get('baseline') or 'main', 'scenarios': request.get('scenarios', []),
                'repetitions': reps, 'outputs_match': True, 'metrics': metrics, 'profile_diff': profile_diff}


def make_runner(project) -> HttpRunner | MockRunner:
    cfg = project.config.get('runner') or {}
    kind = cfg.get('type', 'mock')
    if kind == 'http':
        return HttpRunner(cfg)
    if kind == 'mock':
        return MockRunner(cfg, project.state_dir)
    raise HilError(f'Unknown runner type {kind!r}; use "http" or "mock"', 2)
