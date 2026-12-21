"""Secret-named keys with an identifier prefix, as in `.env` files and `env` output.

Kept apart from tests/test_redact.py, which imports the FastAPI app, so these run without it.
Every value here is fake.
"""
import json

import pytest

from backend.redact import redact_text, redact_value
from backend.tracer import Tracer


@pytest.mark.parametrize('raw,expected', [
    ('DB_PASSWORD=hunter2abc9', 'DB_PASSWORD=[REDACTED:assigned_secret]'),
    ('export GITHUB_TOKEN=abcd1234efgh5678', 'export GITHUB_TOKEN=[REDACTED:assigned_secret]'),
    ('AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY',
     'AWS_SECRET_ACCESS_KEY=[REDACTED:assigned_secret]'),
    ('aws_secret_access_key = wJalrXUtnFEMI/K7MDENG', 'aws_secret_access_key = [REDACTED:assigned_secret]'),
    ('SLACK_BOT_TOKEN=abc12345def', 'SLACK_BOT_TOKEN=[REDACTED:assigned_secret]'),
    ('STRIPE_SECRET=abc123def456', 'STRIPE_SECRET=[REDACTED:assigned_secret]'),
    ('MY_APP_API_KEY: "zx81spectrum42"', 'MY_APP_API_KEY: "[REDACTED:assigned_secret]"'),
    ('{"OPENROUTER_API_KEY": "or-v1-0a1b2c3d4e5f"}', '{"OPENROUTER_API_KEY": "[REDACTED:assigned_secret]"}'),
    ("ci_job_token='glcbt-64_abcd1234'", "ci_job_token='[REDACTED:assigned_secret]'"),
    # A literal that merely starts with `$` is still a value, not a variable reference.
    ('DB_PASSWORD="$ecret123!"', 'DB_PASSWORD="[REDACTED:assigned_secret]"'),
])
def test_prefixed_secret_keys_are_masked(raw, expected):
    assert redact_text(raw, 'secrets') == (expected, 1)


def test_env_dump_masks_every_secret_and_keeps_the_rest():
    env = '\n'.join([
        'HOME=/home/dev',
        'PWD=/home/dev/agent-tracer',
        'DATABASE_PASSWORD=s3cretPassw0rd',
        'NPM_TOKEN=npm1234abcdEFGH',
        'MAX_TOKENS=4096',
        'PATH=/usr/local/bin:/usr/bin',
    ])
    text, count = redact_text(env, 'secrets')
    assert count == 2
    assert 's3cretPassw0rd' not in text and 'npm1234abcdEFGH' not in text
    for kept in ('HOME=/home/dev', 'PWD=/home/dev/agent-tracer', 'MAX_TOKENS=4096', 'PATH=/usr/local/bin:/usr/bin'):
        assert kept in text


@pytest.mark.parametrize('safe', [
    'max_tokens=4096 input_tokens=1200',
    'total_token_count=99999999',
    'x_token_id=12345678',
    'db_password = os.environ["DB_PASSWORD"]',
    'my_token = get_token()',
    'next_page_token: abc',
    'OLDPWD=/home/dev/project',
    # Tokenizer special tokens are not credentials, with or without a prefix.
    '{"bos_token": "<|begin_of_text|>", "eos_token": "<|eot_id|>", "pad_token": "<|finetune_right_pad|>"}',
    '{"token": "<|begin_of_text|>"}',
    # Shell variable references name a secret without holding it.
    '--env AGENT_TRACER_INGEST_TOKEN="$SMOKE_TOKEN"',
    'DB_PASSWORD=$DB_PASS1',
    "GH_TOKEN='${CI_TOKEN_2}'",
])
def test_prefixed_lookalikes_are_left_alone(safe):
    assert redact_text(safe, 'secrets') == (safe, 0)


def test_prefixed_masking_is_idempotent():
    once, _ = redact_text('GITHUB_TOKEN=abcd1234efgh5678 DB_PASSWORD="hunter2abc9"', 'secrets')
    assert redact_text(once, 'secrets') == (once, 0)


def test_tool_output_with_env_file_is_redacted_before_storage():
    tracer = Tracer(redaction='secrets')
    s = tracer.create()
    event = tracer.emit(s, 'tool.after', 'bash', {
        'arguments': {'command': 'cat .env'},
        'result': 'OPENAI_BASE_URL=http://localhost:8000\nPROD_DB_PASSWORD=hunter2abc9\n',
    })
    assert 'hunter2abc9' not in json.dumps(event)
    assert event['redacted'] == 1
    assert 'OPENAI_BASE_URL=http://localhost:8000' in event['payload']['result']


def test_redact_value_walks_into_strings_under_prefixed_keys():
    out, count = redact_value({'stdout': ['SENTRY_AUTH_TOKEN=sntrys_abc123XYZ'], 'note': 'ok'}, 'secrets')
    assert out == {'stdout': ['SENTRY_AUTH_TOKEN=[REDACTED:assigned_secret]'], 'note': 'ok'} and count == 1
