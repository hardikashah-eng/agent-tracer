"""The LLM judge sends trace excerpts to an external endpoint; secrets must be masked first.

Secret-shaped test values are assembled from pieces so the source file itself holds no
literal a secret scanner would flag.
"""
from backend.advisor.judge import CallableJudge, excerpt, redact, run_judge
from backend.advisor.model import build_trace

AWS_SECRET = 'wJalrXUtnFEMI' + '/K7MDENG/bPxRfi' + 'CYFAKEFAKEKEY'
AWS_KEY_ID = 'AKIA' + 'Q3FAKE' + 'FAKEFAKE12'
GH_APP_TOKEN = 'gh' + 's_' + 'Fa1e' * 9
BASIC = 'dXNlcjpw' + 'YXNzd29yZDEyMzQ='
COOKIE = 'sessionid=' + 'abc123def456ghi789'
PEM = ('-----BEGIN RSA ' + 'PRIVATE KEY-----\nMIIEow' + 'IBAAKCAQEAfake\n'
       '-----END RSA ' + 'PRIVATE KEY-----')
JWT = 'eyJ' + 'hbGciOiJIUzI1NiJ9' + '.eyJ' + 'zdWIiOiIxMjM0NTYifQ' + '.' + 'c2lnbmF0dXJlZmFrZQ'


def test_prefixed_secret_names_in_text():
    for line in (f'AWS_SECRET_ACCESS_KEY={AWS_SECRET}', f'export DB_PASSWORD={AWS_SECRET}',
                 f'"OPENAI_API_KEY": "{AWS_SECRET}"'):
        assert AWS_SECRET not in redact(line), line


def test_provider_token_shapes_in_text():
    text = redact(f'id={AWS_KEY_ID} gh={GH_APP_TOKEN} Authorization: Basic {BASIC} jwt={JWT}\n{PEM}')
    for secret in (AWS_KEY_ID, GH_APP_TOKEN, BASIC, JWT, 'MIIEowIBAAKCAQEAfake'):
        assert secret not in text, secret


def test_secret_named_fields_in_structured_values():
    value = {'headers': {'cookie': COOKIE, 'x-api-key': 'k' * 3 + 'abc'},
             'env': {'AWS_SECRET_ACCESS_KEY': AWS_SECRET}}
    text = excerpt(value, 2000)
    assert COOKIE not in text and AWS_SECRET not in text and 'kkkabc' not in text


def test_ordinary_text_and_token_counts_stay_readable():
    text = excerpt({'max_tokens': 400000, 'usage': {'input_tokens': 123456}, 'note': 'password reset docs'}, 2000)
    assert '400000' in text and '123456' in text and 'password reset docs' in text


def test_redaction_happens_before_truncation():
    # A secret straddling the cut must not leave its head behind.
    text = excerpt('x' * 20 + f' AWS_SECRET_ACCESS_KEY={AWS_SECRET}', 60)
    assert AWS_SECRET[:10] not in text


def test_prompts_sent_to_the_judge_hold_no_secrets():
    events = [
        {'seq': 1, 'kind': 'llm.before', 'name': 'model', 'call_id': 'l1', 'payload': {}},
        {'seq': 2, 'kind': 'llm.after', 'name': 'model', 'call_id': 'l1',
         'payload': {'usage': {'input_tokens': 10, 'output_tokens': 5}, 'output': 'read the env file'}},
        {'seq': 3, 'kind': 'tool.before', 'name': 'read_file', 'call_id': 't1',
         'payload': {'arguments': {'path': '.env', 'headers': {'cookie': COOKIE}}}},
        {'seq': 4, 'kind': 'tool.after', 'name': 'read_file', 'call_id': 't1',
         'payload': {'result': f'AWS_ACCESS_KEY_ID={AWS_KEY_ID}\nAWS_SECRET_ACCESS_KEY={AWS_SECRET}\n'
                               f'GH_APP={GH_APP_TOKEN}\n{PEM}'}},
    ]
    trace = build_trace('s1', events, status='completed')
    trace.goal = 'Deploy with AWS_SECRET_ACCESS_KEY=' + AWS_SECRET
    prompts = []

    def fake(prompt):
        prompts.append(prompt)
        return '{"appropriate": true, "better_tool": null, "reason": "ok", "confidence": 0.9}'

    run = run_judge(CallableJudge(fake), [trace])
    assert run.calls == 1 and prompts
    sent = '\n'.join(prompts)
    for secret in (AWS_SECRET, AWS_KEY_ID, GH_APP_TOKEN, COOKIE, 'MIIEowIBAAKCAQEAfake'):
        assert secret not in sent, secret
