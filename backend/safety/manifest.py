"""Safety manifest: which code is safety-relevant, at which ASIL, and what each ASIL requires.

ISO 26262 does not fix numeric coverage targets or code-review independence for
coding work; those come from the project's safety plan. The defaults below
follow ISO 26262-6:2018 Table 9 ("highly recommended" structural coverage
metrics per ASIL) with 100% targets, and require an independent human review
for ASIL B and above. Override them in the manifest to match your safety plan.
"""
from __future__ import annotations

import copy
import fnmatch
import hashlib
import json
from pathlib import Path
from typing import Any

ASIL_ORDER = ('QM', 'A', 'B', 'C', 'D')

DEFAULT_MANIFEST: dict[str, Any] = {
    'requirement_pattern': r'\b(?:REQ|SR|FSR|TSR|SWR|SSR)-\d+\b',
    'default_asil': 'QM',
    'components': [],
    'test_path_patterns': ['test/*', 'tests/*', '*/test/*', '*/tests/*', 'test_*', '*/test_*', '*_test.*',
                           '*_tests.*', '*Test.*'],
    'asil_requirements': {
        'QM': {'required_verification': [], 'coverage': {}, 'independent_review': False,
               'requirement_test_link': False, 'implements_tag': False},
        'A': {'required_verification': ['unit_test', 'static_analysis'], 'coverage': {'statement': 1.0},
              'independent_review': False, 'requirement_test_link': False, 'implements_tag': False},
        'B': {'required_verification': ['unit_test', 'static_analysis'], 'coverage': {'statement': 1.0, 'branch': 1.0},
              'independent_review': True, 'requirement_test_link': True, 'implements_tag': False},
        'C': {'required_verification': ['unit_test', 'static_analysis'], 'coverage': {'statement': 1.0, 'branch': 1.0},
              'independent_review': True, 'requirement_test_link': True, 'implements_tag': False},
        'D': {'required_verification': ['unit_test', 'static_analysis'],
              'coverage': {'statement': 1.0, 'branch': 1.0, 'mcdc': 1.0}, 'independent_review': True,
              'requirement_test_link': True, 'implements_tag': False},
    },
    # Lowest ASIL at which an added suppression, an untraced edit, or a weakened test blocks the gate.
    # Below it these findings are warnings.
    'blocking_asil': 'A',
    # Requirement statuses (case-insensitive) that count as approved in the requirements baseline.
    'approved_statuses': ['approved', 'baselined', 'released', 'accepted', 'verified', 'done'],
}


def asil_rank(asil: str | None) -> int:
    try:
        return ASIL_ORDER.index((asil or 'QM').upper())
    except ValueError as exc:
        raise ValueError(f'Unknown ASIL {asil!r}; expected one of {", ".join(ASIL_ORDER)}') from exc


def max_asil(values) -> str:
    values = [v for v in values if v]
    return max(values, key=asil_rank) if values else 'QM'


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _strings(value, label: str, field: str, *, patterns: bool = False) -> list[str]:
    """``value`` as a list of strings, or a ValueError naming ``field``; path patterns are normalised.

    A bare string is rejected rather than wrapped: iterating it would match one
    character at a time, so ``"src/brake/*"`` would classify every path through
    its ``*`` and other patterns would match nothing.
    """
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        hint = f' (write [{json.dumps(value)}])' if isinstance(value, str) else ''
        raise ValueError(f'{label}: {field} must be a list of strings, got {type(value).__name__}{hint}')
    return [normalize_path(v) for v in value if v] if patterns else value


def _validate_shape(manifest: dict, label: str) -> None:
    """Check the list-valued fields the classifier and rules iterate, in place."""
    comps = manifest['components']
    if not isinstance(comps, list):
        raise ValueError(f'{label}: components must be a list of objects, got {type(comps).__name__}')
    for i, comp in enumerate(comps):
        if not isinstance(comp, dict):
            raise ValueError(f'{label}: components[{i}] must be an object, got {type(comp).__name__}')
        where = f'components[{i}]' + (f' ({comp["name"]})' if isinstance(comp.get('name'), str) else '')
        for key in ('paths', 'test_paths'):
            if comp.get(key) is not None:
                comp[key] = _strings(comp[key], label, f'{where}.{key}', patterns=True)
    manifest['test_path_patterns'] = _strings(manifest['test_path_patterns'], label, 'test_path_patterns',
                                              patterns=True)
    manifest['approved_statuses'] = _strings(manifest['approved_statuses'], label, 'approved_statuses')
    levels = manifest['asil_requirements']
    if not isinstance(levels, dict) or not all(isinstance(v, dict) for v in levels.values()):
        raise ValueError(f'{label}: asil_requirements must map each ASIL to an object')
    for asil, req in levels.items():
        if 'required_verification' in req:
            _strings(req['required_verification'], label, f'asil_requirements.{asil}.required_verification')


def load_manifest(source: str | Path | dict | None = None) -> dict:
    """Merge a manifest (path or dict) over the defaults and validate ASIL labels."""
    if source is None:
        user = {}
    elif isinstance(source, dict):
        user = source
    else:
        user = json.loads(Path(source).read_text(encoding='utf-8'))
    manifest = _merge(DEFAULT_MANIFEST, user)
    asil_rank(manifest['default_asil'])
    asil_rank(manifest['blocking_asil'])
    _validate_shape(manifest, 'manifest' if source is None or isinstance(source, dict) else str(source))
    for comp in manifest['components']:
        if not comp.get('name') or not comp.get('paths'):
            raise ValueError('Each component needs a name and at least one path pattern')
        comp['asil'] = (comp.get('asil') or 'QM').upper()
        asil_rank(comp['asil'])
    return manifest


def manifest_digest(manifest: dict) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode('utf-8')).hexdigest()


def normalize_path(path: str) -> str:
    path = str(path).replace('\\', '/')
    while path.startswith('./'):
        path = path[2:]
    return path.lstrip('/')


def _matches(path: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(path, p) or fnmatch.fnmatchcase(path, p.rstrip('/') + '/*') for p in patterns or [])


def classify_path(path: str, manifest: dict) -> dict:
    """Return the component, ASIL and test-file flag for a repository path."""
    path = normalize_path(path)
    hits = [c for c in manifest['components'] if _matches(path, c.get('paths')) or _matches(path, c.get('test_paths'))]
    comp = max(hits, key=lambda c: asil_rank(c['asil'])) if hits else None
    is_test = (bool(comp) and _matches(path, comp.get('test_paths'))) or _matches(path, manifest['test_path_patterns'])
    return {'path': path, 'component': comp['name'] if comp else None,
            'asil': comp['asil'] if comp else manifest['default_asil'].upper(), 'is_test': is_test}


def requirements_for(asil: str, manifest: dict) -> dict:
    return manifest['asil_requirements'].get(asil.upper(), manifest['asil_requirements']['QM'])


def is_blocking(asil: str, manifest: dict) -> bool:
    return asil_rank(asil) >= asil_rank(manifest['blocking_asil'])
