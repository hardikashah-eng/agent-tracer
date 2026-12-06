"""Pre-edit gate: decide whether an agent may edit a file, before the edit happens.

The post-hoc rules flag a missing or invalid requirement after the session.
The preflight check stops it up front: an edit to code at or above the
manifest's ``blocking_asil`` is refused unless the session cites a known,
approved requirement allocated to that component.
"""
from __future__ import annotations

from .manifest import classify_path, is_blocking, max_asil
from .requirements import Baseline


def preflight(path: str, requirement_ids: list[str] | None, manifest: dict, baseline: Baseline | None = None) -> dict:
    info = classify_path(path, manifest)
    ids = [r for r in (requirement_ids or []) if r]
    known = {r: baseline.get(r) for r in ids} if baseline is not None else {}
    asil = max_asil([info['asil']] + [item['asil'] for item in known.values() if item and item['asil']])
    blocking = is_blocking(asil, manifest)
    reasons, warnings = [], []

    def problem(message):
        (reasons if blocking else warnings).append(message)

    if not ids:
        problem(f'{info["path"]} is ASIL {asil} code; the session must cite a requirement ID before editing it.')
    if baseline is not None:
        unknown = [r for r, item in known.items() if item is None]
        if unknown:
            problem(f'Requirement(s) not in the {baseline.source} baseline: {", ".join(unknown)}.')
        draft = [r for r, item in known.items() if item and not baseline.is_approved(item)]
        if draft:
            statuses = ', '.join(
                f'{r} ({known[r].get("status") or "no status"})' for r in draft
            )
            problem(f'Requirement(s) not approved: {statuses}.')
        allocated = [item for item in known.values() if item and item['components']]
        if allocated and not any(info['component'] in item['components'] for item in allocated):
            owners = sorted({c for item in allocated for c in item['components']})
            problem(f'{info["path"]} is in {info["component"] or "unmapped code"}, but the cited requirement(s) are '
                    f'allocated to {", ".join(owners)}.')
    elif ids and blocking:
        warnings.append('No requirements baseline configured; requirement IDs were not cross-checked.')
    return {'allowed': not reasons, 'path': info['path'], 'component': info['component'], 'path_asil': info['asil'],
            'asil': asil, 'requirement_ids': ids, 'reasons': reasons, 'warnings': warnings}
