"""Requirements baseline: the source of truth that cited requirement IDs are checked against.

The baseline is a frozen export from the requirements tool (Jira, Polarion,
DOORS...), taken when the check runs. Its digest goes into the evidence record
so a check can be reproduced against the same baseline.

Baseline format::

    {"source": "jira", "exported_at": "2026-11-27T10:00:00Z",
     "requirements": [{"id": "SWR-142", "title": "Clamp brake torque", "status": "Approved",
                       "asil": "B", "component": "brake_ctrl", "verified_by": ["tests/brake/test_torque.cpp"]}]}

Convert a Jira REST search response with::

    python -m backend.safety.requirements jira-search.json --asil-field customfield_10100 -o requirements.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from .manifest import parse_asil

DEFAULT_APPROVED = ('approved', 'baselined', 'released', 'accepted', 'verified', 'done')


class Baseline:
    def __init__(self, data: dict, approved_statuses=DEFAULT_APPROVED):
        self.source = data.get('source', 'unknown')
        self.exported_at = data.get('exported_at')
        self.approved = {s.lower() for s in approved_statuses}
        self.items: dict[str, dict] = {}
        for raw in data.get('requirements', []):
            if not isinstance(raw, dict) or not raw.get('id'):
                raise ValueError('Each requirement needs an id')
            item = dict(raw)
            if item.get('asil') not in (None, ''):
                item['asil_label'] = str(item['asil']).strip()
                item['asil'], item['asil_decomposed_from'] = parse_asil(item['asil'])
            else:
                item['asil'] = None
            comps = item.get('component', item.get('components'))
            item['components'] = [comps] if isinstance(comps, str) else list(comps or [])
            item['verified_by'] = [str(v).strip() for v in (item.get('verified_by') or []) if str(v).strip()]
            self.items[str(item['id'])] = item
        self.digest = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode('utf-8')).hexdigest()

    def get(self, req_id: str) -> dict | None:
        return self.items.get(req_id)

    def is_approved(self, item: dict) -> bool:
        return str(item.get('status', '')).lower() in self.approved


def load_baseline(source: str | Path | dict | None, approved_statuses=None) -> Baseline | None:
    if source is None:
        return None
    data = source if isinstance(source, (dict, list)) else json.loads(Path(source).read_text(encoding='utf-8'))
    if isinstance(data, list):
        data = {'requirements': data}
    return Baseline(data, approved_statuses or DEFAULT_APPROVED)


def _field(fields: dict, name: str | None) -> Any:
    if not name:
        return None
    value = fields.get(name)
    if isinstance(value, dict):
        return value.get('value', value.get('name'))
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return value[0].get('value', value[0].get('name'))
    return value


def from_jira(search: dict, asil_field: str | None = None, verified_by_field: str | None = None) -> dict:
    """Convert a Jira REST /search response (issues[].key, fields.*) into a baseline."""
    reqs = []
    for issue in search.get('issues', []):
        f = issue.get('fields') or {}
        verified = _field(f, verified_by_field) if verified_by_field else None
        reqs.append({
            'id': issue.get('key'),
            'title': f.get('summary'),
            'status': (f.get('status') or {}).get('name'),
            'asil': _field(f, asil_field),
            'components': [c.get('name') for c in f.get('components') or [] if c.get('name')],
            'verified_by': ([v.strip() for v in verified.split(',') if v.strip()] if isinstance(verified, str)
                            else (verified or [])),
        })
    return {'source': 'jira', 'exported_at': search.get('exported_at'), 'requirements': reqs}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.safety.requirements',
                                     description='Convert a Jira REST search export into a requirements baseline.')
    parser.add_argument('input', help='Jira REST /search response JSON')
    parser.add_argument('--asil-field', help='Jira field holding the ASIL (e.g. customfield_10100)')
    parser.add_argument('--verified-by-field', help='Jira field listing verifying tests (comma separated)')
    parser.add_argument('-o', '--output', help='Write the baseline here instead of stdout')
    args = parser.parse_args(argv)
    baseline = from_jira(json.loads(Path(args.input).read_text(encoding='utf-8')), args.asil_field, args.verified_by_field)
    load_baseline(baseline)  # validate
    out = json.dumps(baseline, indent=2) + '\n'
    if args.output:
        Path(args.output).write_text(out, encoding='utf-8')
        print(f"Wrote {len(baseline['requirements'])} requirements to {args.output}")
    else:
        sys.stdout.write(out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
