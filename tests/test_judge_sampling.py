"""LLM judge sampling and verdict parsing (no FastAPI needed)."""
import json

from backend.advisor.judge import CallableJudge, JudgeOptions, _select_tool_calls, run_judge, summarize_run, \
    tool_selection_findings
from backend.advisor.model import SessionTrace, ToolCall


def _call(sid, name, seq, ok=True):
    return ToolCall(session_id=sid, name=name, seq=seq, end_seq=seq + 1, arguments={'q': seq}, result={'r': seq},
                    ok=ok, error_class=None if ok else 'boom', duration_ms=1.0, upstream_ms=None, result_tokens=10,
                    result_tokens_reported=False, used_ratio=None, transport='local', server='local',
                    ownership='own', kind='read', llm_turn=0)


def _trace(sid, tools, failing=()):
    calls = [_call(sid, name, i * 2, ok=name not in failing) for i, name in enumerate(tools)]
    return SessionTrace(id=sid, status='completed', events=[], tool_calls=calls)


def test_limit_is_spread_across_sessions():
    traces = [_trace(f's{i}', [f'tool{k}' for k in range(5)]) for i in range(10)]
    picked = _select_tool_calls(traces, 25)
    assert len(picked) == 25
    # Round-robin: every session gets judged, not just the first five.
    assert {t.id for t, _ in picked} == {f's{i}' for i in range(10)}
    counts = {}
    for t, _ in picked:
        counts[t.id] = counts.get(t.id, 0) + 1
    assert max(counts.values()) - min(counts.values()) <= 1


def test_failures_still_come_first_and_each_session_tool_once():
    traces = [_trace('a', ['x', 'y', 'x']), _trace('b', ['y', 'z'], failing=('z',)), _trace('c', ['x'], failing=('x',))]
    picked = _select_tool_calls(traces, 10)
    assert [(t.id, c.name, c.ok) for t, c in picked[:2]] == [('b', 'z', False), ('c', 'x', False)]
    keys = [(t.id, c.name) for t, c in picked]
    assert len(keys) == len(set(keys)) == 5
    assert _select_tool_calls([], 5) == []


def test_string_false_verdict_is_not_read_as_appropriate():
    def fake(prompt):
        return json.dumps({'appropriate': 'false', 'better_tool': 'search_code', 'reason': 'grep is slow',
                           'confidence': 0.9})

    run = run_judge(CallableJudge(fake), [_trace('s', ['grep_repo'])], options=JudgeOptions(max_result_usage=0))
    assert run.errors == []
    assert run.tool_selection[0]['appropriate'] is False
    assert summarize_run(run)['tool_selection_flagged'] == 1
    assert tool_selection_findings(run)[0]['tool'] == 'grep_repo'


def test_unreadable_verdict_becomes_an_error_not_a_pass():
    run = run_judge(CallableJudge(lambda p: '{"appropriate": "maybe", "confidence": 0.9}'), [_trace('s', ['t'])],
                    options=JudgeOptions(max_result_usage=0))
    assert run.tool_selection == [] and run.errors and run.errors[0]['kind'] == 'tool_selection'


def test_as_bool_values():
    from backend.advisor.judge import _as_bool

    assert _as_bool(None, True) is True and _as_bool(None, False) is False
    assert _as_bool(True, False) is True and _as_bool(False, True) is False
    assert _as_bool(' False ', True) is False and _as_bool('TRUE', False) is True
    assert _as_bool('no', True) is False and _as_bool('yes', False) is True
    assert _as_bool(0, True) is False and _as_bool(1, False) is True
