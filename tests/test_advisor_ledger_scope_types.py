"""Ledger scopes are strings (CLI KEY=VALUE, API dict[str, str]); session metadata is JSON.

A scope must match JSON booleans and numbers by their JSON text, and must not match a session
that lacks the key just because the scope value is the string "None".
"""
from backend.advisor.ledger import evaluate_ledger, make_entry
from backend.advisor.metrics import in_scope

RID = 'failure_loop:get_issue'


def _row(i, started_at, metadata):
    return {'session_id': f's{i}', 'started_at': started_at, 'metadata': metadata, 'success': True,
            'input_tokens': 1000, 'model_turns': 3, 'tool_failures': 2, 'wall_ms': 500,
            'waste': {RID: 400}, 'occurrences': {RID: 2}}


def _report(rows):
    rec = {'id': RID, 'title': 'Retry loop', 'detector': 'failure_loop', 'tool': 'get_issue', 'ownership': 'harness',
           'estimated_savings_per_session': {'tokens': 400}}
    return {'recommendations': [rec], 'session_metrics': rows}


def test_scope_matches_json_boolean_metadata():
    row = {'metadata': {'canary': True, 'prompt_version': 2}}
    assert in_scope(row, {'canary': 'true'})
    assert in_scope(row, {'canary': 'True'})  # Python's str form, as older entries may hold
    assert not in_scope(row, {'canary': 'false'})
    assert in_scope(row, {'prompt_version': '2'})


def test_scope_value_none_does_not_match_missing_key():
    assert not in_scope({'metadata': {}}, {'region': 'None'})
    assert not in_scope({'metadata': None}, {'region': 'None'})
    assert in_scope({'metadata': {'region': None}}, {'region': 'null'})


def test_scope_with_non_dict_metadata_is_out_of_scope_not_a_crash():
    assert not in_scope({'metadata': ['not', 'a', 'dict']}, {'agent': 'bot'})
    assert in_scope({'metadata': ['not', 'a', 'dict']}, {})


def test_ledger_baseline_counts_sessions_tagged_with_json_boolean():
    rows = [_row(i, 1000 + i, {'canary': True}) for i in range(4)]
    rows += [_row(10 + i, 3000 + i, {'canary': True}) for i in range(3)]
    entry = make_entry(_report(rows), RID, applied_at=2000, scope={'canary': 'true'})
    assert entry['baseline']['sessions'] == 4
    evaluated = evaluate_ledger([entry], _report(rows))['entries'][0]
    assert evaluated['after']['sessions'] == 3
    assert evaluated['status'] != 'awaiting_data'
