"""Cohort spend per human-accepted traced session, with rubric and costing coverage."""
from collections import Counter

from .usage import session_usage

OUTCOME_LABEL = 'reviewed_outcome'


def review_history(labels: list[dict]) -> list[dict]:
    """Versioned, session-level reviews in durable insertion order, not clock order."""
    return [label for label in labels
            if label.get('name') == OUTCOME_LABEL and label.get('rubric_version')
            and label.get('target', {}).get('type') == 'session'
            and label.get('value') in ('accepted', 'failed')]


def summarize_outcomes(bodies: list[dict], labels: list[dict], prices: list[dict]) -> dict:
    current = {label['session_id']: label for label in review_history(labels)}
    outcomes = Counter(accepted=0, failed=0, unreviewed=0)
    sources = Counter(reported=0, inferred=0, unpriced=0)
    rubrics = set()
    spend = Counter(reported=0.0, inferred=0.0)
    sessions = []
    for body in bodies:
        sid = body['id']
        report = session_usage(body['events'], prices, sid)
        calls = report['calls']
        missing = sum(call['cost_source'] is None for call in calls)
        sources.update(call['cost_source'] or 'unpriced' for call in calls)
        for src in ('reported', 'inferred'):
            spend[src] += sum(call['cost_usd'] for call in calls if call['cost_source'] == src)
        review = current.get(sid)
        verdict = review['value'] if review else 'unreviewed'
        rubric = review['rubric_version'] if review else None
        outcomes[verdict] += 1
        if rubric is not None:
            rubrics.add(rubric)
        sessions.append({'session_id': sid, 'verdict': verdict, 'rubric_version': rubric,
                         'observed_cost_usd': report['totals']['cost_usd'], 'unpriced_calls': missing})
    total = round(sum(spend.values()), 6)
    reasons = []
    if outcomes['unreviewed']:
        reasons.append('unreviewed_sessions')
    if len(rubrics) > 1:
        reasons.append('mixed_rubric_versions')
    if sources['unpriced']:
        reasons.append('unpriced_calls')
    if not outcomes['accepted']:
        reasons.append('no_accepted_sessions')
    return {'outcomes': dict(outcomes), 'rubric_versions': sorted(rubrics), 'sessions': sessions,
            'observed_cost_usd': total,
            'reported_cost_usd': round(spend['reported'], 6), 'inferred_cost_usd': round(spend['inferred'], 6),
            'calls_by_cost_source': dict(sources),
            'cost_per_accepted_usd': round(total / outcomes['accepted'], 6) if not reasons else None,
            'withheld_reasons': reasons,
            'note': 'Cost covers recorded calls, including failures and retries. One traced session equals one outcome. '
                    'Not a cross-cohort ranking or a provider invoice.'}
