"""Tool-selection recommendations count only the sessions the LLM judge flagged.

No FastAPI imports, so this runs without the server dependencies.
"""
import json

from backend.advisor import analyze_sessions
from backend.advisor.judge import CallableJudge
from backend.advisor.recommend import recommend
from backend.advisor.report import to_html, to_markdown


def _session(sid, tool='grep_repo'):
    events = []

    def ev(kind, name, payload, call_id, ts):
        events.append({'seq': len(events) + 1, 'ts': ts, 'kind': kind, 'name': name, 'call_id': call_id,
                       'payload': payload})

    ev('agent.start', 'agent', {'goal': 'Find callers of compute_margin'}, None, 1000.0)
    ev('llm.before', 'model', {}, 'l1', 1000.0)
    ev('llm.after', 'model', {'output': 'I will search.', 'usage': {'input_tokens': 500, 'output_tokens': 5}}, 'l1', 1001.0)
    ev('tool.before', tool, {'arguments': {'pattern': f'needle-{sid}'}}, 't1', 1001.0)
    ev('tool.after', tool, {'result': {'hits': 1}}, 't1', 1002.0)
    return {'id': sid, 'events': events}


def _judge_flagging(flagged_sid):
    def complete(prompt):
        if 'TOOL SELECTION' in prompt:
            return json.dumps({'appropriate': f'needle-{flagged_sid}' not in prompt, 'better_tool': 'search_code',
                               'reason': 'an index exists', 'confidence': 0.9})
        return json.dumps({'used_ratio': 1.0, 'confidence': 0.9})
    return CallableJudge(complete)


def test_tool_selection_affects_only_flagged_sessions():
    sessions = [_session(f's{i}') for i in range(1, 5)]
    report = analyze_sessions(sessions, judge=_judge_flagging('s1'))
    assert report['judge']['tool_selection_judged'] == 4 and report['judge']['tool_selection_flagged'] == 1
    rec = next(r for r in report['recommendations'] if r['detector'] == 'tool_selection')
    assert rec['sessions_analyzed'] == 4
    assert rec['sessions_affected'] == 1
    assert 'Affects 1/4 sessions' in to_markdown(report)
    assert '1/4 sessions' in to_html(report)


def test_recommend_reads_sessions_for_tool_selection_and_keeps_dead_schema_on_all():
    findings = [
        {'detector': 'tool_selection', 'dimension': 'efficacy', 'tool': 'grep_repo', 'session_id': None, 'seqs': [],
         'severity': 'medium', 'detail': 'judge', 'metrics': {'flagged': 2, 'judged': 10},
         'savings': {'tokens': 0, 'ms': 0.0, 'turns': 0.0}, 'confidence': 'llm_judge', 'sessions': ['a', 'b'],
         'evidence_items': [{'session_id': 'a', 'seq': 1, 'reason': 'r'}, {'session_id': 'b', 'seq': 2, 'reason': 'r'}]},
        # dead_schema's 'sessions' lists where the tool WAS used; its schema cost reaches every session.
        {'detector': 'dead_schema', 'dimension': 'efficiency', 'tool': 'jira', 'session_id': None, 'ownership': 'third_party',
         'seqs': [], 'severity': 'low', 'detail': 'unused', 'metrics': {}, 'savings': {'tokens': 100, 'ms': 0.0, 'turns': 0.0},
         'confidence': 'heuristic', 'sessions': ['a']},
    ]
    recs = {r['detector']: r for r in recommend(findings, 10, {}, {})}
    assert recs['tool_selection']['sessions_affected'] == 2
    assert recs['dead_schema']['sessions_affected'] == 10
