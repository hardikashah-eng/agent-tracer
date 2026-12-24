"""The Claude Code importer picks the session model the same way in every process."""
import json
import os
import subprocess
import sys
from pathlib import Path

from backend.importers import claude_code

ROOT = Path(__file__).resolve().parent.parent


def _transcript(path, calls):
    """Write a Claude Code transcript: one user prompt, then one assistant response per model in calls."""
    rows = [{'type': 'user', 'sessionId': 'tie-session', 'uuid': 'u0', 'timestamp': '2026-12-02T08:00:00Z',
             'message': {'role': 'user', 'content': 'pick a model'}}]
    for i, model in enumerate(calls, 1):
        rows.append({'type': 'assistant', 'sessionId': 'tie-session', 'uuid': f'a{i}',
                     'timestamp': f'2026-12-02T08:00:{i:02d}Z',
                     'message': {'id': f'msg-{i}', 'model': model, 'role': 'assistant',
                                 'content': [{'type': 'text', 'text': f'reply {i}'}],
                                 'usage': {'input_tokens': 10, 'output_tokens': 1}}})
    path.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
    return path


def test_tied_models_resolve_to_the_first_seen(tmp_path):
    s = claude_code.parse(_transcript(tmp_path / 'tie.jsonl', ['model-b', 'model-a']))
    assert [e['payload']['model'] for e in s['events'] if e['kind'] == 'llm.after'] == ['model-b', 'model-a']
    assert s['metadata']['model'] == 'model-b'


def test_three_way_tie_resolves_to_the_first_seen(tmp_path):
    calls = ['zeta', 'alpha', 'mid', 'mid', 'alpha', 'zeta']
    assert claude_code.parse(_transcript(tmp_path / 'tie3.jsonl', calls))['metadata']['model'] == 'zeta'


def test_most_used_model_still_wins(tmp_path):
    calls = ['model-b', 'model-a', 'model-a']
    assert claude_code.parse(_transcript(tmp_path / 'major.jsonl', calls))['metadata']['model'] == 'model-a'


def test_model_is_the_same_under_every_hash_seed(tmp_path):
    """max(set(...)) broke ties by string-hash order, which PYTHONHASHSEED changes per process."""
    log = _transcript(tmp_path / 'tie.jsonl', ['model-b', 'model-a'])
    code = ('import sys; from pathlib import Path; from backend.importers import claude_code; '
            "print(claude_code.parse(Path(sys.argv[1]))['metadata']['model'])")
    seen = set()
    for seed in range(8):
        env = dict(os.environ, PYTHONHASHSEED=str(seed))
        out = subprocess.run([sys.executable, '-c', code, str(log)], cwd=ROOT, env=env,
                             capture_output=True, text=True, check=True)
        seen.add(out.stdout.strip())
    assert seen == {'model-b'}
