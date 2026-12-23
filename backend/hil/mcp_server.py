"""Minimal stdio MCP server exposing the HIL loop as tools (standard library only).

    {"mcpServers": {"hil": {"command": "python3", "args": ["-m", "backend.hil.mcp_server"],
                            "env": {"PYTHONPATH": "/path/to/agent-tracer", "AGENT_HIL_PROJECT": "/path/to/project"}}}}

Tools: hil_check, hil_run, hil_wait, hil_status, hil_cancel, hil_suggest, hil_gate. Each
returns the same summary text as the CLI, plus the full JSON result.
``hil_run`` defaults to background mode, because a HIL job outlasts a tool call.
"""
from __future__ import annotations

import json
import math
import os
import sys

from . import core
from .config import HilError, load_project

PROTOCOL = '2025-06-18'
TOOLS = [
    {'name': 'hil_check', 'description': 'Predict the HIL impact of the current working tree and plan HIL scope. Uses no rig time. '
     'Call it on candidate changes to compare alternatives.', 'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'hil_run', 'description': 'If the change needs HIL: build for the target, submit the planned scenarios, and (unless '
     'background) wait for and evaluate the result. Reuses a finished result for the same build. Returns pass/fail with '
     'regressed metrics and the profile diff path, or a job id in background mode.',
     'inputSchema': {'type': 'object', 'properties': {
         'background': {'type': 'boolean', 'default': True, 'description': 'Submit and return a job id immediately'},
         'force': {'type': 'boolean', 'default': False, 'description': 'Ignore a cached result for this build'}}}},
    {'name': 'hil_wait', 'description': 'Wait for a submitted HIL job (default: the latest pending one) up to timeout_minutes.',
     'inputSchema': {'type': 'object', 'properties': {'job': {'type': 'string'},
                                                      'timeout_minutes': {'type': 'number', 'default': 5}}}},
    {'name': 'hil_status', 'description': 'List HIL jobs, or poll one job once.',
     'inputSchema': {'type': 'object', 'properties': {'job': {'type': 'string'}}}},
    {'name': 'hil_cancel', 'description': 'Cancel a HIL job.',
     'inputSchema': {'type': 'object', 'properties': {'job': {'type': 'string'}}, 'required': ['job']}},
    {'name': 'hil_suggest', 'description': 'Ranked remedies to reduce the HIL impact of the current change, each with a '
     'predicted score, trade-off and how to prove it safe; targets functions a failed HIL run named. With llm=true, also '
     'returns LLM-written patches that applied cleanly, scored lower and passed the verify command. Pass applied=<remedy id> '
     'after applying a remedy so HIL can confirm it.',
     'inputSchema': {'type': 'object', 'properties': {'llm': {'type': 'boolean', 'default': False},
                                                      'applied': {'type': 'string'}}}},
    {'name': 'hil_gate', 'description': 'Is the current change cleared for finishing or pushing (HIL passed or not required)?',
     'inputSchema': {'type': 'object', 'properties': {}}},
]


def _str(args: dict, key: str, required: bool = False) -> str | None:
    value = args.get(key)
    if value is None:
        if required:
            raise HilError(f'{key} is required', 2)
        return None
    if not isinstance(value, str):
        raise HilError(f'{key} must be a string', 2)
    return value


def _bool(args: dict, key: str, default: bool) -> bool:
    value = args.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise HilError(f'{key} must be true or false', 2)
    return value


def _minutes(args: dict, key: str, default: float) -> float:
    value = args.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise HilError(f'{key} must be a non-negative number', 2)
    return value


def call_tool(name: str, args: dict, cwd: str | None = None) -> dict:
    if not isinstance(args, dict):
        raise HilError('arguments must be an object', 2)
    project = load_project(cwd or os.environ.get('AGENT_HIL_PROJECT'))
    if name == 'hil_check':
        info = core.check(project)
        return {'status': 'checked', 'code': 0, 'build': info['build_id'], 'impact': info['impact'], 'plan': info['plan'],
                'summary': f"Predicted impact {info['impact']['tier']} ({info['impact']['score']:.2f}); HIL plan "
                           f"{info['plan']['tier']}: {', '.join(info['plan']['scenarios']) or 'no pre-merge HIL'}."}
    if name == 'hil_run':
        return core.run(project, background=_bool(args, 'background', True), force=_bool(args, 'force', False))
    if name == 'hil_wait':
        return core.wait(project, _str(args, 'job'), timeout_minutes=_minutes(args, 'timeout_minutes', 5))
    if name == 'hil_status':
        return core.status(project, _str(args, 'job'))
    if name == 'hil_cancel':
        return core.cancel(project, _str(args, 'job', required=True))
    if name == 'hil_suggest':
        return core.suggest(project, llm=_bool(args, 'llm', False), applied=_str(args, 'applied'))
    if name == 'hil_gate':
        g = core.gate(project)
        return {**g, 'status': 'cleared' if g['satisfied'] else 'blocked', 'code': 0 if g['satisfied'] else 1,
                'summary': g['reason']}
    raise HilError(f'Unknown tool {name}', 2)


def handle(message: dict) -> dict | None:
    if not isinstance(message, dict):
        return {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid Request'}}
    method, mid = message.get('method'), message.get('id')
    if mid is None:
        return None  # notification
    if message.get('params') is not None and not isinstance(message['params'], dict):
        return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32602, 'message': 'params must be an object'}}
    if method == 'initialize':
        version = (message.get('params') or {}).get('protocolVersion') or PROTOCOL
        return {'jsonrpc': '2.0', 'id': mid, 'result': {'protocolVersion': version, 'capabilities': {'tools': {}},
                                                         'serverInfo': {'name': 'agent-tracer-hil', 'version': '1.0.0'}}}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {'tools': TOOLS}}
    if method == 'tools/call':
        params = message.get('params') or {}
        try:
            out = call_tool(params.get('name'), params.get('arguments') or {})
            is_error = out.get('code', 0) not in (0, 1)
        except HilError as exc:
            out, is_error = {'status': 'error', 'code': exc.code, 'summary': str(exc)}, True
        except Exception as exc:  # a bad argument or state file must not stop the server for the rest of the session
            out = {'status': 'error', 'code': 2,
                   'summary': f'Internal error in {params.get("name")}: {type(exc).__name__}: {exc}'}
            is_error = True
        text = out['summary'] + '\n\n' + json.dumps({k: v for k, v in out.items() if k != 'summary'}, default=str)
        return {'jsonrpc': '2.0', 'id': mid, 'result': {'content': [{'type': 'text', 'text': text}], 'isError': is_error}}
    return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32601, 'message': f'Method not found: {method}'}}


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}}
        else:
            try:
                reply = handle(message)
            except Exception as exc:  # keep serving the next request
                mid = message.get('id') if isinstance(message, dict) else None
                reply = {'jsonrpc': '2.0', 'id': mid,
                         'error': {'code': -32603, 'message': f'Internal error: {type(exc).__name__}: {exc}'}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + '\n')
            sys.stdout.flush()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
