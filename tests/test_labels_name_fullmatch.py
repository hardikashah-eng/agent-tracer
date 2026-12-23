"""Label names must match the whole string: a trailing newline is not a valid name.

No FastAPI import here, so these run without the web stack installed.
"""
import pytest

from backend import labels

EVENTS = [{'seq': 1, 'ts': 10.0, 'kind': 'agent.start', 'name': 'agent', 'call_id': None, 'payload': {}}]


@pytest.mark.parametrize('name', ['correct\n', 'quality\n', 'a' * 64 + '\n', 'root_cause\r\n'])
def test_validate_rejects_trailing_newline(name):
    with pytest.raises(ValueError, match='Label name'):
        labels.validate(name, True)


def test_make_label_rejects_trailing_newline():
    with pytest.raises(ValueError, match='Label name'):
        labels.make_label('s1', EVENTS, {'name': 'correct\n', 'value': True})


@pytest.mark.parametrize('name', ['correct', 'a', 'a' * 64, 'root_cause', 'eval:v1.2-final'])
def test_validate_still_accepts_valid_names(name):
    assert labels.validate(name, True)['name'] == name


def test_newline_variant_cannot_split_summary():
    store = labels.SQLiteLabels(':memory:')
    try:
        store.add(labels.make_label('s1', EVENTS, {'name': 'correct', 'value': True}))
        with pytest.raises(ValueError):
            store.add(labels.make_label('s1', EVENTS, {'name': 'correct\n', 'value': False}))
        assert list(labels.summarize(store.list())) == ['correct']
    finally:
        store.close()
