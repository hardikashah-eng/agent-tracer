"""search_events must cut its excerpt around the real match.

'İ' (U+0130) lower-cases to two code points, so an index found in ``text.lower()`` drifts away
from the same spot in ``text``. Before the fix the excerpt could miss the match entirely.
"""
import json

from backend import trace_mcp
from backend.storage import SQLiteStore
from backend.tracer import Session


class Reader:
    def __init__(self, payload, name='tool'):
        self.body = {'id': 's1', 'events': [{'seq': 1, 'kind': 'tool.start', 'name': name, 'payload': payload}]}

    def load(self):
        return [self.body]

    def get(self, session_id):
        return self.body


def excerpt(payload, query, name='tool'):
    answer = trace_mcp.search_events(Reader(payload, name), {'query': query})
    assert answer['summary'].startswith('1 matching'), answer
    return answer['matches'][0]['excerpt']


def test_excerpt_contains_match_after_expanding_characters():
    text = excerpt({'path': 'İ' * 100 + ' needle ' + 'z' * 200}, 'needle')
    assert 'needle' in text


def expected(payload, match, name='tool'):
    full = f'{name} ' + json.dumps(payload, ensure_ascii=False)
    at = full.index(match)
    return '...' + full[at - 80:at + len(match) + 80]


def test_excerpt_has_80_characters_either_side_of_the_match():
    payload = {'note': 'İstanbul' * 30 + ' FooBar ' + 'tail' * 40}
    assert excerpt(payload, 'foobar') == expected(payload, 'FooBar')


def test_query_with_expanding_character_is_not_cut_short():
    payload = {'city': 'İ' * 100 + 'İSTANBUL' + 'y' * 100}
    assert excerpt(payload, 'İstanbul') == expected(payload, 'İSTANBUL')


def test_match_inside_an_expanded_character_maps_to_that_character():
    # 'i' alone matches the first code point of 'İ'.lower(); the excerpt starts from 'İ' itself.
    text = excerpt({'a': 'İ'}, 'i', name='Q')
    assert 'İ' in text


def test_ascii_and_greek_sigma_unchanged():
    assert excerpt({'a': 'x' * 200 + 'LOGIN' + 'y' * 200}, 'login') == '...' + 'x' * 80 + 'LOGIN' + 'y' * 80
    assert 'ΟΔΟΣ' in excerpt({'street': 'ΟΔΟΣ'}, 'ΟΔΟΣ')


def test_through_the_sqlite_reader(tmp_path):
    path = tmp_path / 'traces.sqlite3'
    store = SQLiteStore(path)
    store.save_many([Session(id='s-unicode', status='completed', seq=1, events=[
        {'seq': 1, 'ts': 1.0, 'kind': 'tool.after', 'name': 'read_file', 'call_id': None, 'parent_call_id': None,
         'payload': {'result': 'İ' * 120 + ' ERROR: disk full ' + '.' * 200}}])])
    store.close()
    reply = trace_mcp.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                              'params': {'name': 'search_events', 'arguments': {'query': 'disk full'}}},
                             trace_mcp.TraceReader(str(path)))
    text = reply['result']['content'][0]['text']
    body = json.loads(text.partition('\n\n')[2])
    assert 'ERROR: disk full' in body['matches'][0]['excerpt']
