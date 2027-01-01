"""The Codex importer picks the session model the same way in every process."""
import json
import os
import subprocess
import sys
from pathlib import Path

from backend.importers import codex

ROOT = Path(__file__).resolve().parent.parent


def _rollout(path, turns):
    """Write a Codex rollout with one model call per (model, n) turn, n calls each."""
    rows, sec, total = [], 0, 0

    def row(kind, payload):
        nonlocal sec
        rows.append({'timestamp': f'2026-12-02T08:{sec // 60:02d}:{sec % 60:02d}.000Z', 'type': kind, 'payload': payload})
        sec += 1

    row('session_meta', {'id': 'tie-session'})
    for model, n in turns:
        row('turn_context', {'model': model})
        row('event_msg', {'type': 'user_message', 'message': f'use {model}'})
        for _ in range(n):
            total += 11
            row('response_item', {'type': 'message', 'role': 'assistant',
                                  'content': [{'type': 'output_text', 'text': 'ok'}]})
            row('event_msg', {'type': 'token_count', 'info': {
                'total_token_usage': {'input_tokens': total, 'output_tokens': 1, 'total_tokens': total + 1},
                'last_token_usage': {'input_tokens': 10, 'output_tokens': 1, 'total_tokens': 11}}})
    path.write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
    return path


def test_tied_models_resolve_to_the_first_seen(tmp_path):
    s = codex.parse(_rollout(tmp_path / 'tie.jsonl', [('model-b', 1), ('model-a', 1)]))
    assert [e['payload']['model'] for e in s['events'] if e['kind'] == 'llm.after'] == ['model-b', 'model-a']
    assert s['metadata']['model'] == 'model-b'


def test_three_way_tie_resolves_to_the_first_seen(tmp_path):
    turns = [('zeta', 2), ('alpha', 2), ('mid', 2)]
    assert codex.parse(_rollout(tmp_path / 'tie3.jsonl', turns))['metadata']['model'] == 'zeta'


def test_most_used_model_still_wins(tmp_path):
    turns = [('model-b', 1), ('model-a', 2)]
    assert codex.parse(_rollout(tmp_path / 'major.jsonl', turns))['metadata']['model'] == 'model-a'


def test_model_is_the_same_under_every_hash_seed(tmp_path):
    """max(set(...)) broke ties by string-hash order, which PYTHONHASHSEED changes per process."""
    log = _rollout(tmp_path / 'tie.jsonl', [('model-b', 1), ('model-a', 1)])
    code = ('import sys; from backend.importers import codex; '
            "print(codex.parse(sys.argv[1])['metadata']['model'])")
    seen = set()
    for seed in range(8):
        env = dict(os.environ, PYTHONHASHSEED=str(seed))
        out = subprocess.run([sys.executable, '-c', code, str(log)], cwd=ROOT, env=env,
                             capture_output=True, text=True, check=True)
        seen.add(out.stdout.strip())
    assert seen == {'model-b'}
