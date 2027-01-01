"""Savings-ledger status for findings that carry no token waste (no FastAPI needed)."""
from backend.advisor import analyze_sessions
from backend.advisor.ledger import evaluate_entry, evaluate_ledger, make_entry


class Run:
    """Tracer-shaped events with explicit timestamps."""

    def __init__(self, sid, start):
        self.sid, self.ts, self.seq, self.n, self.events = sid, float(start), 0, 0, []

    def ev(self, kind, name, payload, call_id, dt=0.0):
        self.ts += dt
        self.seq += 1
        self.events.append({'seq': self.seq, 'ts': self.ts, 'kind': kind, 'name': name,
                            'call_id': call_id, 'payload': payload})

    def llm(self, input_tokens=1000):
        self.n += 1
        self.ev('llm.before', 'model', {}, f'l{self.n}')
        self.ev('llm.after', 'model', {'output': 'ok', 'usage': {'input_tokens': input_tokens, 'output_tokens': 50}},
                f'l{self.n}', 1.0)

    def tool(self, name, args, ok=True, dt=0.5, upstream_ms=None):
        self.n += 1
        cid = f't{self.n}'
        self.ev('tool.before', name, {'arguments': args}, cid)
        payload = {'result': {'rows': 1}} if ok else {'error': 'Bad request'}
        if upstream_ms is not None:
            payload['upstream_ms'] = upstream_ms
        self.ev('tool.after' if ok else 'tool.error', name, payload, cid, dt)

    def body(self):
        return {'id': self.sid, 'events': self.events, 'status': 'completed', 'metadata': {'agent': 'bot'}}


def slow_tools(sid, start, dt, upstream_ms):
    r = Run(sid, start)
    r.ev('agent.start', 'agent', {}, None)
    r.llm()
    for i in range(3):
        r.tool('search', {'q': f'x{i}'}, dt=dt, upstream_ms=upstream_ms)
    r.llm()
    return r.body()


def flaky_tool(sid, start, failures):
    r = Run(sid, start)
    r.ev('agent.start', 'agent', {}, None)
    r.llm()
    for i in range(2):
        r.tool('get_issue', {'key': f'A-{i}'}, ok=i >= failures)
        r.llm()
    return r.body()


def entry_for(report, detector, applied_at=2000):
    rid = next(r['id'] for r in report['recommendations'] if r['detector'] == detector)
    return make_entry(report, rid, applied_at=applied_at)


def test_protocol_overhead_fix_that_removes_the_finding_is_realized():
    # 800 of every 1000 ms is spent outside the upstream API, in every session.
    before = [slow_tools(f'b{i}', 1000 + i * 100, dt=1.0, upstream_ms=200) for i in range(4)]
    entry = entry_for(analyze_sessions(before), 'protocol_overhead')
    assert entry['baseline']['waste_tokens_mean'] == 0 and entry['baseline']['finding_share'] == 1.0
    # After the change the overhead is gone and the runs are faster.
    after = [slow_tools(f'a{i}', 3000 + i * 100, dt=0.25, upstream_ms=240) for i in range(3)]
    e = evaluate_ledger([entry], analyze_sessions(before + after))['entries'][0]
    assert e['after']['finding_share'] == 0.0 and e['realized']['primary_metric_change'] < 0
    assert e['status'] == 'realized', e['explanation']


def test_high_error_rate_fix_that_stops_failures_is_realized():
    before = [flaky_tool(f'b{i}', 1000 + i * 100, failures=1) for i in range(4)]
    entry = entry_for(analyze_sessions(before), 'high_error_rate')
    assert entry['baseline']['waste_tokens_mean'] == 0 and entry['baseline']['tool_failures_mean'] == 1
    after = [flaky_tool(f'a{i}', 3000 + i * 100, failures=0) for i in range(3)]
    e = evaluate_ledger([entry], analyze_sessions(before + after))['entries'][0]
    assert e['after']['finding_share'] == 0.0 and e['realized']['primary_metric_change'] == -1
    assert e['status'] == 'realized', e['explanation']


def test_finding_that_stopped_is_never_reported_as_no_change():
    before = [slow_tools(f'b{i}', 1000 + i * 100, dt=1.0, upstream_ms=200) for i in range(4)]
    entry = entry_for(analyze_sessions(before), 'protocol_overhead')
    # Same wall time, but the overhead finding no longer appears in two of three sessions.
    after = [slow_tools('a0', 3000, dt=1.0, upstream_ms=200)] + \
            [slow_tools(f'a{i}', 3000 + i * 100, dt=1.0, upstream_ms=990) for i in (1, 2)]
    e = evaluate_ledger([entry], analyze_sessions(before + after))['entries'][0]
    assert 0 < e['after']['finding_share'] < 1
    assert e['status'] != 'no_effect', e['explanation']


def test_zero_waste_finding_absent_from_the_baseline_is_not_realized():
    before = [slow_tools(f'b{i}', 1000 + i * 100, dt=1.0, upstream_ms=200) for i in range(4)]
    report = analyze_sessions(before)
    entry = entry_for(report, 'protocol_overhead')
    # A baseline where the finding never appeared (other scope): nothing can be credited to the change.
    entry['baseline'] = {**entry['baseline'], 'finding_share': 0.0}
    after = [slow_tools(f'a{i}', 3000 + i * 100, dt=0.25, upstream_ms=240) for i in range(3)]
    e = evaluate_entry(entry, analyze_sessions(before + after))
    assert e['status'] != 'realized'


def test_token_waste_findings_keep_the_waste_halved_rule():
    def loop(sid, start, attempts):
        r = Run(sid, start)
        r.llm(2000)
        for _ in range(attempts):
            r.tool('get_issue', {'key': 'A-1'}, ok=False)
            r.llm(2000)
        r.tool('get_issue', {'key': 'A-1', 'cloud': 'c'})
        r.llm(2000)
        return r.body()
    before = [loop(f'b{i}', 1000 + i * 100, 3) for i in range(4)]
    entry = entry_for(analyze_sessions(before), 'failure_loop')
    assert entry['baseline']['waste_tokens_mean'] > 0
    fixed = [loop(f'a{i}', 3000 + i * 100, 1) for i in range(3)]
    assert evaluate_ledger([entry], analyze_sessions(before + fixed))['entries'][0]['status'] == 'realized'
    # The finding still recurs in every session: not realized.
    still = [loop(f'c{i}', 3000 + i * 100, 2) for i in range(3)]
    assert evaluate_ledger([entry], analyze_sessions(before + still))['entries'][0]['status'] != 'realized'
