"""A manifest requirement_pattern with capturing groups must still yield whole requirement IDs."""
import json

import pytest

from backend.safety import check_session, load_manifest
from backend.safety.__main__ import main as safety_cli
from backend.safety.extract import extract


def _events(goal, **payload):
    return [{'seq': 1, 'kind': 'agent.start', 'payload': {'goal': goal, **payload}}]


@pytest.mark.parametrize('pattern', [
    r'\b(?:SWR|TSR)-\d+\b',   # documented form, no groups
    r'\b(SWR|TSR)-\d+\b',     # one capturing group
    r'\b(SWR|TSR)-(\d+)\b',   # two capturing groups
    r'(?P<kind>SWR|TSR)-\d+',  # named group
])
def test_goal_ids_are_whole_matches(pattern):
    manifest = load_manifest({'requirement_pattern': pattern})
    facts = extract(_events('Implement SWR-12 and TSR-3 brake ramp'), manifest)
    assert facts.context.requirement_ids == ['SWR-12', 'TSR-3']


def test_goal_object_id_with_grouped_pattern():
    manifest = load_manifest({'requirement_pattern': r'(SWR)-(\d+)'})
    facts = extract(_events({'id': 'SWR-40', 'text': 'Tune the ramp'}), manifest)
    assert facts.context.requirement_ids == ['SWR-40']


def test_grouped_pattern_mixed_with_listed_ids_does_not_crash():
    manifest = load_manifest({'requirement_pattern': r'\b(SWR)-(\d+)\b'})
    report = check_session({'id': 's1', 'events': _events('Implement SWR-12', requirements=['SWR-7'])}, manifest)
    assert report['requirement_ids'] == ['SWR-12', 'SWR-7']


def test_cli_reports_whole_ids_with_grouped_pattern(tmp_path, capsys):
    manifest = tmp_path / 'safety.json'
    manifest.write_text(json.dumps({'requirement_pattern': r'\b(SWR|TSR)-(\d+)\b'}), encoding='utf-8')
    session = tmp_path / 'session.json'
    session.write_text(json.dumps({'id': 's1', 'events': _events('Fix TSR-9', requirements=['SWR-1'])}),
                       encoding='utf-8')
    code = safety_cli([str(session), '--manifest', str(manifest), '--format', 'json'])
    assert code == 0
    assert json.loads(capsys.readouterr().out)['sessions'][0]['requirement_ids'] == ['SWR-1', 'TSR-9']
