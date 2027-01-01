"""The advisor HTML report's embedded JSON must parse the way a browser reads it.

Content of a <script> element is raw text: the browser does not decode &quot; or &lt; there, so
JSON.parse(document.getElementById('advisor-data').textContent) sees exactly the bytes written.
html.parser handles script content the same way, so it stands in for the browser here.

No FastAPI import here, so these run where the API test dependencies are missing.
"""
import json
from html.parser import HTMLParser

from backend.advisor import analyze_sessions
from backend.advisor import report as report_module
from backend.advisor.report import to_html

HOSTILE = 'get_issue</script><script>alert("x")</script><!-- & \u2028'


class _Island(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inside, self.text, self.scripts = False, [], 0

    def handle_starttag(self, tag, attrs):
        if tag == 'script':
            self.scripts += 1
            self.inside = dict(attrs).get('id') == 'advisor-data'

    def handle_endtag(self, tag):
        if tag == 'script':
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.text.append(data)


def _session(tool_name):
    events, seq, ts = [], 0, 1000.0
    for i in range(3):
        for kind, payload in (('tool.before', {'arguments': {'k': 1}}), ('tool.error', {'error': 'bad'})):
            seq += 1
            ts += 0.5
            events.append({'seq': seq, 'ts': ts, 'kind': kind, 'name': tool_name, 'call_id': f't{i}',
                           'payload': payload})
    return {'id': 'sess "1" <b>', 'events': events}


def _island(page):
    parser = _Island()
    parser.feed(page)
    parser.close()
    return parser, ''.join(parser.text)


def test_embedded_report_data_parses_as_json():
    report = analyze_sessions([_session('get_issue')])
    parser, text = _island(to_html(report))
    assert parser.scripts == 1
    data = json.loads(text)
    expected = json.loads(json.dumps({'summary': report['summary'],
                                      'recommendations': report['recommendations']}, default=str))
    assert data == expected


def test_hostile_tool_and_session_names_stay_inside_the_island():
    report = analyze_sessions([_session(HOSTILE)])
    assert any(HOSTILE in r['title'] for r in report['recommendations'])
    page = to_html(report)
    parser, text = _island(page)
    assert parser.scripts == 1, 'a user string closed the JSON block and opened another script'
    assert '<script>alert' not in page
    data = json.loads(text)
    assert any(HOSTILE in r['title'] for r in data['recommendations'])
    assert any(ev['session_id'] == 'sess "1" <b>' for r in data['recommendations'] for ev in r['evidence'])


def test_json_island_escapes_only_markup_characters():
    value = {'a': '</script>', 'b': '<!--', 'c': 'x & y', 'd': '\u2028', 'n': [1, 2.5, None, True]}
    text = report_module._json_island(value)
    assert '<' not in text and '>' not in text and '&' not in text
    assert '\u2028' not in text
    assert json.loads(text) == value
