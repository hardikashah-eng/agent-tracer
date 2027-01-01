"""Tool scorecard flags for server-level findings (no FastAPI needed)."""
from backend.advisor import analyze_sessions


class Builder:
    def __init__(self, sid='s1'):
        self.sid, self.events, self.seq, self.ts, self.n = sid, [], 0, 1000.0, 0

    def ev(self, kind, name, payload=None, call_id=None, dt=0.0):
        self.ts += dt
        self.seq += 1
        self.events.append({'seq': self.seq, 'ts': self.ts, 'kind': kind, 'name': name,
                            'call_id': call_id, 'payload': payload or {}})

    def llm(self, dt=1.0):
        self.n += 1
        cid = f'l{self.n}'
        self.ev('llm.before', 'model', {}, cid)
        self.ev('llm.after', 'model', {'output': 'ok', 'usage': {'input_tokens': 1000, 'output_tokens': 50}}, cid, dt)

    def tool(self, name, args, result, dt=0.5, upstream_ms=None, **extra):
        self.n += 1
        cid = f't{self.n}'
        self.ev('tool.before', name, {'arguments': args, **extra}, cid)
        payload = {'result': result}
        if upstream_ms is not None:
            payload['upstream_ms'] = upstream_ms
        self.ev('tool.after', name, payload, cid, dt)

    def session(self):
        return {'id': self.sid, 'events': self.events}


def flags(report):
    return {t['tool']: t['flags'] for t in report['tools']}


def test_chatty_server_finding_flags_each_tool_on_that_server():
    b = Builder()
    for page in range(1, 4):
        b.tool('list_prs', {'page': page}, {'values': [page]}, server='bitbucket')
        b.tool('get_diff', {'id': page}, {'patch': 'x'}, server='bitbucket')
        b.llm()
    report = analyze_sessions([b.session()])
    assert [r['tool'] for r in report['recommendations'] if r['detector'] == 'chatty_tool'] == ['bitbucket']
    f = flags(report)
    assert f['list_prs'] == ['chatty_tool'] and f['get_diff'] == ['chatty_tool']
    assert 'bitbucket' not in f


def test_dead_schema_finding_flags_the_unused_tools_not_the_used_one():
    sessions = []
    for i in range(5):
        b = Builder(f's{i}')
        b.llm()
        b.tool('used_tool', {'i': i}, {'ok': True})
        sessions.append(b.session())
    catalog = {'tools': {'used_tool': {'server': 'jira', 'definition_tokens': 300},
                         'unused_a': {'server': 'jira', 'definition_tokens': 500},
                         'unused_b': {'server': 'jira', 'definition_tokens': 700}}}
    report = analyze_sessions(sessions, catalog)
    f = flags(report)
    assert f['unused_a'] == ['dead_schema'] and f['unused_b'] == ['dead_schema']
    assert f['used_tool'] == []
    # Flagged tools sort first in the scorecard.
    assert [t['tool'] for t in report['tools']][:2] == ['unused_a', 'unused_b']


def test_protocol_overhead_flags_the_slow_server_tools_and_per_tool_findings_still_flag():
    b = Builder()
    for i in range(4):
        b.tool('slow', {'i': i}, {'ok': i}, dt=0.6, upstream_ms=100, server='remote')
        b.llm()
    b.tool('search', {'q': 'same'}, {'hits': [1]})
    b.tool('search', {'q': 'same'}, {'hits': [1]})
    b.llm()
    report = analyze_sessions([b.session()])
    f = flags(report)
    assert 'protocol_overhead' in f['slow']
    assert 'duplicate_fetch' in f['search']
