"""Cohort report counts only recorded runs, not the server's own analysis sessions."""
from backend.infrastructure import correlate
from backend.tracer import Session


def run(sid, status='completed', **metadata):
    return Session(id=sid, status=status, metadata=metadata)


def test_analysis_sessions_are_not_counted_as_runs():
    runs = [run('a', node_id='n1'), run('b', 'failed', node_id='n2')]
    analysis = [run('t', analysis='paired-trials'),
                run('i', analysis='recorded-intervention', source_session_id='a')]
    report = correlate(runs + analysis)
    assert report == correlate(runs)
    assert report['included_runs'] == 2
    assert report['excluded_runs'] == 0
    assert report['missing_metadata_runs'] == 0
    assert all(sid in {'a', 'b'} for g in report['groups'] for sid in g['session_ids'])


def test_unfinished_and_unlabelled_runs_still_count():
    report = correlate([run('a', node_id='n1'), run('b'), run('c', 'running'),
                        run('t', analysis='paired-trials')])
    assert report['included_runs'] == 2
    assert report['excluded_runs'] == 1
    assert report['missing_metadata_runs'] == 1

