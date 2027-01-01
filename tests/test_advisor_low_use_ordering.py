"""large_low_use_result must only count assistant text written after the tool call.

A prompt snapshot replays the whole conversation, so assistant turns written
before a tool call also appear in snapshots taken after it. Those earlier turns
must not count as evidence that the tool's result was used.
"""
from backend.advisor import AdvisorConfig
from backend.advisor.decompose import decompose
from backend.advisor.detectors import detect_session
from backend.advisor.model import build_trace

TERMS = [f'record_{i:03d}_alpha' for i in range(40)]
RESULT = {'rows': [{'name': t, 'note': 'x' * 30} for t in TERMS]}  # large under the test config (50 tokens)
EARLIER = 'Earlier summary of the first search: ' + ' '.join(TERMS)
LATER = 'Final answer: nothing more to report about the second fetch.'


class _Session:
    def __init__(self):
        self.events, self.seq = [], 0

    def ev(self, kind, name, payload=None, call_id=None):
        self.seq += 1
        self.events.append({'seq': self.seq, 'ts': 1000.0 + self.seq, 'kind': kind, 'name': name,
                            'call_id': call_id, 'payload': payload or {}})

    def llm(self, cid, output, messages=None, capture_output=True):
        if messages is not None:
            self.ev('context.snapshot', 'prompt', {'call_id': cid, 'messages': messages})
        self.ev('llm.before', 'model', {}, cid)
        self.ev('llm.after', 'model', {'output': output} if capture_output else {}, cid)

    def tool(self, cid, name, args, result):
        self.ev('tool.before', name, {'arguments': args}, cid)
        self.ev('tool.after', name, {'result': result}, cid)


def _msgs(*pairs):
    return [{'role': role, 'content': text} for role, text in pairs]


def _low_use(session):
    trace = build_trace('s', session.events)
    config = AdvisorConfig(large_result_tokens=50)
    return [f for f in detect_session(trace, decompose(trace), config)
            if f['detector'] == 'large_low_use_result']


def _session(capture_earlier_output):
    s = _Session()
    s.llm('l1', 'call search', _msgs(('user', 'find records')))
    s.tool('t1', 'search_records', {'q': 'a'}, RESULT)
    s.llm('l2', EARLIER, _msgs(('user', 'find records'), ('tool', 'rows')), capture_output=capture_earlier_output)
    # The second fetch returns the same records; nothing written after it uses them.
    s.tool('t2', 'fetch_records', {'q': 'b'}, RESULT)
    s.llm('l3', LATER, _msgs(('user', 'find records'), ('tool', 'rows'), ('assistant', EARLIER), ('tool', 'rows')))
    return s


def test_earlier_turn_replayed_in_later_snapshot_does_not_count_as_use():
    findings = _low_use(_session(capture_earlier_output=True))
    assert [f['tool'] for f in findings] == ['fetch_records']
    assert findings[0]['metrics']['used_ratio'] == 0.0


def test_uncaptured_turn_is_dated_by_its_first_snapshot():
    s = _session(capture_earlier_output=False)
    # The earlier turn's text is only visible in snapshots; one taken before the second fetch already holds it.
    s.events.insert(8, {'seq': 0, 'kind': 'context.snapshot', 'name': 'prompt', 'payload': {
        'messages': _msgs(('user', 'find records'), ('assistant', EARLIER))}})
    for i, e in enumerate(s.events, 1):
        e['seq'] = i
    findings = _low_use(s)
    assert [f['tool'] for f in findings] == ['fetch_records']


def test_text_written_after_the_call_still_counts_as_use():
    s = _Session()
    s.tool('t1', 'fetch_records', {'q': 'b'}, RESULT)
    s.llm('l1', EARLIER)
    s.llm('l2', LATER, _msgs(('tool', 'rows'), ('assistant', EARLIER)))
    assert _low_use(s) == []
