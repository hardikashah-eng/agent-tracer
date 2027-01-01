"""Human labels on sessions, calls and events: verdicts, scores and notes you add while debugging.

A label has a ``name`` (``correct``, ``quality``, ``root_cause``...), a ``value`` that is a
boolean, a number or a short category string, an optional comment and author, and a target:
the whole session, one call (``call_id``) or one event (``seq``). Labels live in their own
table next to the sessions (same SQLite file), so a trace is never edited.

Export them as JSON Lines with the labelled event's kind, name and timings to build a
regression set or an evaluation dataset:

    python -m backend.labels export --db data/agent-tracer.sqlite3 -o labels.jsonl
    python -m backend.labels summary --db data/agent-tracer.sqlite3
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path
from threading import RLock

# fullmatch, not match: with ``$`` a trailing newline still matches, so ``'correct\n'`` slipped through
# and was stored as a separate label name from ``correct``.
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}')
MAX_COMMENT = 2000
MAX_CATEGORY = 200
MAX_AUTHOR = 100


def validate(name, value, comment=None, author=None) -> dict:
    """Return the cleaned fields or raise ValueError with a reason a person can act on."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError('Label name must be 1-64 letters, digits, _ . : or -, starting with a letter or digit')
    if isinstance(value, bool):
        kind = 'boolean'
    elif isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError('Numeric label values must be finite')
        kind = 'numeric'
    elif isinstance(value, str) and value.strip() and len(value) <= MAX_CATEGORY:
        kind, value = 'categorical', value.strip()
    else:
        raise ValueError(f'Label value must be true/false, a number, or text of 1-{MAX_CATEGORY} characters')
    if comment is not None and (not isinstance(comment, str) or len(comment) > MAX_COMMENT):
        raise ValueError(f'Comment must be text of at most {MAX_COMMENT} characters')
    if author is not None and (not isinstance(author, str) or len(author) > MAX_AUTHOR):
        raise ValueError(f'Author must be text of at most {MAX_AUTHOR} characters')
    return {'name': name, 'value': value, 'data_type': kind, 'comment': comment or None, 'author': author or None}


def resolve_target(events, seq=None, call_id=None) -> dict:
    """Check the target exists in the session and describe it; session-level when both are None."""
    if seq is not None and call_id is not None:
        raise ValueError('Label one event (seq) or one call (call_id), not both')
    if seq is not None:
        if isinstance(seq, bool) or not isinstance(seq, int):
            raise ValueError('seq must be an integer')
        event = next((e for e in events if e.get('seq') == seq), None)
        if event is None:
            raise LookupError(f'No event with seq {seq} in this session')
        return {'type': 'event', 'seq': seq, 'call_id': event.get('call_id'),
                'kind': event.get('kind'), 'name': event.get('name')}
    if call_id is not None:
        if not isinstance(call_id, str) or not call_id:
            raise ValueError('call_id must be text')
        related = [e for e in events if e.get('call_id') == call_id]
        if not related:
            raise LookupError(f'No call {call_id} in this session')
        first = related[0]
        # Call ids are only unique among open calls, so this pins the label to the first call with
        # the id: its family (kind) and start seq. export_rows reads that one call back, see call_events.
        return {'type': 'call', 'seq': first.get('seq'), 'call_id': call_id,
                'kind': str(first.get('kind', '')).split('.')[0], 'name': first.get('name')}
    return {'type': 'session', 'seq': None, 'call_id': None, 'kind': None, 'name': None}


def _family(event) -> str:
    return str(event.get('kind', '')).split('.')[0]


CALL_FAMILIES = ('llm', 'tool')
COMPLETIONS = ('after', 'error', 'failed', 'incomplete')


def call_events(events, family, call_id, seq=None) -> list[dict]:
    """The events of one call: one occurrence of (family, call_id), not every event with that id.

    Call ids are only unique among open calls, and an llm call and a tool call can share one, so
    events are grouped per family and split into occurrences the way ``otlp_export._pair`` pairs
    them: a new start, or a completion after the previous one, begins the next occurrence. Events of
    other families that carry the id join the occurrence whose seq range holds them. Returns the
    occurrence holding ``seq`` when given (or an empty list if none does), else the first one.
    """
    if family not in CALL_FAMILIES:
        return [e for e in events if e.get('call_id') == call_id]
    occurrences, current, started, ended = [], None, False, False
    for e in events:
        if e.get('call_id') != call_id or _family(e) != family:
            continue
        suffix = str(e.get('kind', '')).partition('.')[2]
        if current is None or (suffix == 'before' and (started or ended)) or (suffix in COMPLETIONS and ended):
            current, started, ended = [], False, False
            occurrences.append(current)
        current.append(e)
        started = started or suffix == 'before'
        ended = ended or suffix in COMPLETIONS
    if not occurrences:
        return []
    if seq is None:
        chosen = occurrences[0]
    else:
        chosen = next((occ for occ in occurrences if any(e.get('seq') == seq for e in occ)), None)
        if chosen is None:
            return []
    members = {id(e) for e in chosen}
    seqs = [e['seq'] for e in chosen if isinstance(e.get('seq'), (int, float))]
    low, high = (min(seqs), max(seqs)) if seqs else (None, None)

    def belongs(e):
        if id(e) in members:
            return True
        return (low is not None and e.get('call_id') == call_id and _family(e) not in CALL_FAMILIES
                and isinstance(e.get('seq'), (int, float)) and low <= e['seq'] <= high)
    return [e for e in events if belongs(e)]


def make_label(session_id, events, body: dict, now=None) -> dict:
    target = resolve_target(events, body.get('seq'), body.get('call_id'))
    fields = validate(body.get('name'), body.get('value'), body.get('comment'), body.get('author'))
    return {'id': uuid.uuid4().hex, 'session_id': session_id, 'target': target, **fields,
            'created_at': time.time() if now is None else now}


class SQLiteLabels:
    """Labels table in the trace store's SQLite file."""

    def __init__(self, path):
        if str(path) != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS labels (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, '
                        'body TEXT NOT NULL)')
        self.db.execute('CREATE INDEX IF NOT EXISTS labels_session ON labels (session_id)')
        self.db.commit()

    def add(self, label: dict) -> dict:
        with self.lock, self.db:
            self.db.execute('INSERT INTO labels VALUES (?, ?, ?)', (label['id'], label['session_id'], json.dumps(label)))
        return label

    def list(self, session_id=None, name=None) -> list[dict]:
        with self.lock:
            if session_id is None:
                rows = self.db.execute('SELECT body FROM labels ORDER BY rowid')
            else:
                rows = self.db.execute('SELECT body FROM labels WHERE session_id = ? ORDER BY rowid', (session_id,))
            labels = [json.loads(r[0]) for r in rows]
        return [lab for lab in labels if name is None or lab['name'] == name]

    def delete(self, session_id, label_id) -> bool:
        with self.lock, self.db:
            return self.db.execute('DELETE FROM labels WHERE id = ? AND session_id = ?',
                                   (label_id, session_id)).rowcount > 0

    def delete_orphans(self, live_session_ids) -> int:
        """Remove labels whose session no longer exists (expired or deleted)."""
        live = set(live_session_ids)
        with self.lock, self.db:
            gone = [r[0] for r in self.db.execute('SELECT DISTINCT session_id FROM labels') if r[0] not in live]
            removed = 0
            for sid in gone:
                removed += self.db.execute('DELETE FROM labels WHERE session_id = ?', (sid,)).rowcount
        return removed

    def close(self):
        self.db.close()


def summarize(labels: list[dict]) -> dict:
    """Counts per label name: true/false for booleans, mean/min/max for numbers, counts per category."""
    groups = defaultdict(list)
    for lab in labels:
        groups[lab['name']].append(lab)
    out = {}
    for name, items in sorted(groups.items()):
        entry = {'count': len(items), 'sessions': len({i['session_id'] for i in items}),
                 'targets': dict(sorted(_count(i['target']['type'] for i in items).items()))}
        values = [i['value'] for i in items]
        kinds = {i['data_type'] for i in items}
        if kinds == {'boolean'}:
            entry['true'] = sum(values)
            entry['false'] = len(values) - entry['true']
        elif kinds == {'numeric'}:
            entry.update(mean=round(sum(values) / len(values), 4), min=min(values), max=max(values))
        elif kinds == {'categorical'}:
            entry['values'] = dict(sorted(_count(values).items(), key=lambda x: (-x[1], x[0])))
        else:
            entry['type_conflict'] = True
            entry['values_by_type'] = {kind: [
                {'value': v, 'count': count}
                for v, count in sorted(_count(i['value'] for i in items if i['data_type'] == kind).items(),
                                       key=lambda x: (-x[1], str(x[0])))
            ] for kind in sorted(kinds)}
        out[name] = entry
    return out


def _count(values):
    counts = defaultdict(int)
    for v in values:
        counts[v] += 1
    return counts


def export_rows(labels: list[dict], sessions: dict[str, dict]) -> list[dict]:
    """Labels joined with the labelled event, ready for JSON Lines."""
    rows = []
    for lab in labels:
        body = sessions.get(lab['session_id'])
        events = (body or {}).get('events') or []
        target = lab['target']
        if target['type'] == 'call':
            related = call_events(events, target.get('kind'), target['call_id'], target.get('seq'))
        elif target['type'] == 'event':
            related = [e for e in events if e.get('seq') == target['seq']]
        else:
            related = []
        stamps = [e['ts'] for e in related if isinstance(e.get('ts'), (int, float))]
        rows.append({**lab, 'session_status': (body or {}).get('status'), 'session_exists': body is not None,
                     'event_kinds': [e.get('kind') for e in related],
                     'duration_ms': round((max(stamps) - min(stamps)) * 1000, 3) if len(stamps) > 1 else None})
    return rows


def _default_db():
    if os.environ.get('AGENT_TRACER_DB'):
        return os.environ['AGENT_TRACER_DB']
    for candidate in (Path('data/agent-tracer.sqlite3'), Path.home() / '.agent-tracer' / 'agent-tracer.sqlite3'):
        if candidate.exists():
            return str(candidate)
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.labels', description='Export or summarize human labels.')
    parser.add_argument('command', choices=('export', 'summary'))
    parser.add_argument('--db', help='SQLite trace store (default: AGENT_TRACER_DB or the usual locations)')
    parser.add_argument('--name', help='Only labels with this name')
    parser.add_argument('--session', help='Only labels on this session')
    parser.add_argument('-o', '--output', help='Write here instead of stdout')
    args = parser.parse_args(argv)
    db = args.db or _default_db()
    if not db or not Path(db).exists():
        parser.error('no trace database: pass --db or set AGENT_TRACER_DB')
    store = SQLiteLabels(db)
    try:
        labels = store.list(args.session, args.name)
    finally:
        store.close()
    if args.command == 'summary':
        text = json.dumps(summarize(labels), indent=2) + '\n'
    else:
        from .storage import SQLiteStore
        sessions_store = SQLiteStore(db)
        try:
            sessions = {b['id']: b for b in sessions_store.load()}
        finally:
            sessions_store.close()
        text = ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in export_rows(labels, sessions))
    if args.output:
        if not _write_output(Path(args.output), text):
            return 2
        print(f'Wrote {len(labels)} labels to {args.output}', file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


def _write_output(path: Path, text: str) -> bool:
    """Write -o, creating missing parent directories; report an OSError instead of raising it."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    except OSError as exc:
        print(f'error: cannot write labels to {path}: {exc}', file=sys.stderr)
        return False
    return True


if __name__ == '__main__':
    raise SystemExit(main())
