"""Context-ablation runs on a recorded session: the logic behind POST /api/sessions/{id}/experiments.

Kept out of ``main.py`` so it can be tested without FastAPI.
"""
from .causal import experiment


class SnapshotNotFound(LookupError):
    """No ``context.snapshot`` event with the requested seq."""


def run_ablation(tracer, session, snapshot_seq, remove_ids, trials=30, seed=7):
    """Run the surrogate ablation and append it to the trace, unless the trace is restored.

    Restored traces (reloaded after a restart, or imported from OTLP or agent logs) are read-only:
    the command and ingest routes refuse to change them. The surrogate result is deterministic for
    (snapshot, remove_ids, trials, seed), so for a restored trace it is returned without being
    recorded; ``recorded`` in the result says which happened.
    """
    selected = next((e for e in session.events
                     if e.get('kind') == 'context.snapshot' and e.get('seq') == snapshot_seq), None)
    if selected is None:
        raise SnapshotNotFound('Context snapshot not found')
    result = experiment(selected, remove_ids, trials, seed)
    if session.restored:
        return {**result, 'recorded': False}
    tracer.emit(session, 'experiment.completed', 'context-ablation', result)
    return {**result, 'recorded': True}
