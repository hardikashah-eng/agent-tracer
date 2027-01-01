"""python -m backend.usage reads the same session files as the safety CLI, bare event lists included."""
import json

from backend import usage


def _events(call_id='c1', model='model-a', tokens=(10, 5)):
    return [
        {'kind': 'llm.before', 'ts': 1.0, 'name': model, 'call_id': call_id, 'payload': {'model': model}},
        {'kind': 'llm.after', 'ts': 2.0, 'name': model, 'call_id': call_id,
         'payload': {'model': model, 'usage': {'input_tokens': tokens[0], 'output_tokens': tokens[1]}}},
    ]


def _run(tmp_path, capsys, *argv):
    code = usage.main([*argv, '--format', 'json'])
    out, err = capsys.readouterr()
    return code, (json.loads(out) if code == 0 else None), err


def test_bare_event_list_counts_its_calls(tmp_path, capsys):
    path = tmp_path / 'run-7.json'
    path.write_text(json.dumps(_events()), encoding='utf-8')
    code, report, _ = _run(tmp_path, capsys, str(path))
    assert code == 0
    assert report['totals']['calls'] == 1
    assert report['totals']['input_tokens'] == 10
    assert report['totals']['output_tokens'] == 5
    assert [s['session_id'] for s in report['sessions']] == ['run-7']


def test_bare_event_list_can_be_picked_by_file_stem(tmp_path, capsys):
    a, b = tmp_path / 'a.json', tmp_path / 'b.json'
    a.write_text(json.dumps(_events(tokens=(1, 1))), encoding='utf-8')
    b.write_text(json.dumps(_events(tokens=(100, 50))), encoding='utf-8')
    code, report, _ = _run(tmp_path, capsys, str(a), str(b), '--session', 'b')
    assert code == 0
    assert [s['session_id'] for s in report['sessions']] == ['b']
    assert report['totals']['input_tokens'] == 100


def test_session_shapes_keep_their_ids(tmp_path, capsys):
    one = tmp_path / 'one.json'
    one.write_text(json.dumps({'id': 's-one', 'events': _events()}), encoding='utf-8')
    many = tmp_path / 'many.json'
    many.write_text(json.dumps([{'id': 's-two', 'events': _events('c2')}, {'events': _events('c3')}]), encoding='utf-8')
    wrapped = tmp_path / 'wrapped.json'
    wrapped.write_text(json.dumps({'sessions': [{'id': 's-four', 'events': _events('c4')}]}), encoding='utf-8')
    code, report, _ = _run(tmp_path, capsys, str(one), str(many), str(wrapped))
    assert code == 0
    assert [s['session_id'] for s in report['sessions']] == ['s-one', 's-two', 'many-1', 's-four']
    assert report['totals']['calls'] == 4


def test_unrecognised_file_exits_2_with_a_message(tmp_path, capsys):
    path = tmp_path / 'odd.json'
    path.write_text(json.dumps({'foo': 1}), encoding='utf-8')
    code, _, err = _run(tmp_path, capsys, str(path))
    assert code == 2
    assert 'Unrecognised session format' in err


def test_invalid_json_exits_2_with_a_message(tmp_path, capsys):
    path = tmp_path / 'broken.json'
    path.write_text('{not json', encoding='utf-8')
    code, _, err = _run(tmp_path, capsys, str(path))
    assert code == 2
    assert err.startswith('error:')
