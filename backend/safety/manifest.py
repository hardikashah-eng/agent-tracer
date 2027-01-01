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


def _is_absolute(path: str) -> bool:
    return path.startswith('/') or (len(path) >= 3 and path[0].isalpha() and path[1] == ':' and path[2] == '/')


def relative_to_root(path: str, root: str | None) -> str:
    """``path`` relative to the project ``root`` when it is an absolute path inside it, else ``path`` unchanged.

    Coding agents such as Claude Code pass absolute paths to their edit tools
    (``/work/app/src/brake/a.c``), while manifest patterns are repository-relative
    (``src/brake/*``). Windows drive paths compare case-insensitively.
    """
    import posixpath

    path = str(path).replace('\\', '/')
    if not root or not _is_absolute(path):
        return path
    base = posixpath.normpath(str(root).replace('\\', '/'))
    if not _is_absolute(base):
        return path
    full = posixpath.normpath(path)
    fold = base[1:2] == ':'
    a, b = (full.lower(), base.lower()) if fold else (full, base)
    prefix = b if b.endswith('/') else b + '/'
    return full[len(prefix):] if a.startswith(prefix) and len(a) > len(prefix) else path


def _matches(path: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(path, p) or fnmatch.fnmatchcase(path, p.rstrip('/') + '/*') for p in patterns or [])


def classify_path(path: str, manifest: dict, root: str | None = None) -> dict:
    """Return the component, ASIL and test-file flag for a repository path.

    ``root`` is the project directory; an absolute ``path`` inside it is made relative first.
    """
    path = normalize_path(relative_to_root(path, root))
    hits = [c for c in manifest['components'] if _matches(path, c.get('paths')) or _matches(path, c.get('test_paths'))]
    comp = max(hits, key=lambda c: asil_rank(c['asil'])) if hits else None
    is_test = (bool(comp) and _matches(path, comp.get('test_paths'))) or _matches(path, manifest['test_path_patterns'])
    return {'path': path, 'component': comp['name'] if comp else None,
            'asil': comp['asil'] if comp else manifest['default_asil'].upper(), 'is_test': is_test}


def requirements_for(asil: str, manifest: dict) -> dict:
    return manifest['asil_requirements'].get(asil.upper(), manifest['asil_requirements']['QM'])


def is_blocking(asil: str, manifest: dict) -> bool:
    return asil_rank(asil) >= asil_rank(manifest['blocking_asil'])
