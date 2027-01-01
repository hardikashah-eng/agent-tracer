"""The overview footer must not call every match shown when --limit cut the list."""
import backend.overview as ov
from backend.storage import SQLiteStore
from backend.tracer import Session


def _runs(count):
    return [{'id': f'run-{i}', 'status': 'completed' if i % 2 else 'failed',
             'events': [{'seq': 1, 'ts': 1000.0 + i, 'kind': 'agent.start', 'name': 'agent', 'payload': {}}]}
            for i in range(count)]


def test_table_footer_counts_listed_rows_when_limited():
    report = ov.overview(_runs(5), limit=2)
    lines = ov.to_table(report, now=2000.0).splitlines()
    assert len(lines) == 1 + 2 + 1  # header, two rows, footer
    assert lines[-1] == '2 of 5 matching sessions shown; 5 in total (completed 2, failed 3). Raise --limit to see more.'


def test_table_footer_with_filter_and_limit():
    report = ov.overview(_runs(6), status='failed', limit=1)
    assert ov.to_table(report, now=2000.0).splitlines()[-1] == (
        '1 of 3 matching sessions shown; 6 in total (completed 3, failed 3). Raise --limit to see more.')


def test_markdown_footer_counts_listed_rows_when_limited():
    report = ov.overview(_runs(5), limit=3)
    assert ov.to_markdown(report).splitlines()[-1] == '3 of 5 matching sessions; 5 in total. Raise --limit to see more.'


def test_footers_unchanged_when_everything_fits():
    report = ov.overview(_runs(3), limit=20)
    assert ov.to_table(report, now=2000.0).splitlines()[-1] == '3 of 3 sessions shown (completed 1, failed 2).'
    assert ov.to_markdown(report).splitlines()[-1] == '3 of 3 sessions.'
    filtered = ov.overview(_runs(3), status='failed')
    assert ov.to_table(filtered, now=2000.0).splitlines()[-1] == '2 of 3 sessions shown (completed 1, failed 2).'


def test_cli_footer_with_limit(tmp_path, capsys):
    db = tmp_path / 'traces.sqlite3'
    store = SQLiteStore(db)
    for body in _runs(4):
        store.save(Session(id=body['id'], status=body['status'], events=body['events'], seq=1))
    store.close()
    assert ov.main(['--db', str(db), '-n', '1']) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3
    assert lines[-1].startswith('1 of 4 matching sessions shown; 4 in total')
