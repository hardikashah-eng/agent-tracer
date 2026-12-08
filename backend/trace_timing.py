"""Explicit timing provenance; raw exporter timestamps are not a shared clock."""


def timing_report(events):
    starts = {}
    pairs = []
    for event in events:
        cid = event.get('call_id')
        if not cid:
            continue
        operation, _, state = event.get('kind', '').partition('.')
        if operation not in ('llm', 'tool', 'agent'):
            continue
        key = operation, cid
        if state == 'before':
            starts[key] = event
        elif state in ('after', 'error', 'incomplete') and key in starts:
            start = starts.pop(key)
            first, last = start.get('source_time_ns'), event.get('source_time_ns')
            domain = start.get('clock_domain')
            if state == 'incomplete':
                reason = 'incomplete'
            elif not domain or not event.get('clock_domain'):
                reason = 'clock-unavailable'
            elif domain != event['clock_domain']:
                reason = 'different-clock-domains'
            elif not (isinstance(first, str) and isinstance(last, str)
                      and first.isascii() and last.isascii() and first.isdecimal() and last.isdecimal()
                      and len(first) <= 20 and len(last) <= 20):
                reason = 'clock-unavailable'
            elif int(last) < int(first):
                reason = 'clock-went-backward'
            else:
                reason = None
            pairs.append({
                'call_id': cid, 'kind': operation, 'start_seq': start['seq'], 'end_seq': event['seq'],
                'start_clock_domain': domain, 'end_clock_domain': event.get('clock_domain'),
                'elapsed_ms': (int(last) - int(first)) / 1e6 if reason is None else None,
                'unknown_reason': reason,
            })
    return {
        'calls': pairs,
        'event_order': 'recorded-or-export-timestamp-order-not-cross-clock-causality',
        'cross_clock_wait_ms': None,
        'warning': 'Only paired events on the same clock have an elapsed time. Cross-clock waits are unknown.',
    }
