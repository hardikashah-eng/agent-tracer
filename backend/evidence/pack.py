"""Load, validate and digest Evidence Packs (schema v0).

An evidence pack is one JSON document per AI-assisted change. ``validate_pack`` runs two layers:

1. the JSON Schema in ``schemas/evidence-pack-v0.json`` (checked with the bundled validator), and
2. consistency rules a schema cannot state: supported schema version, a released schema hash,
   ``seq`` values that identify one trajectory entry each, timestamps in order, renamed files
   that name their previous path, and a matching ``integrity.content_sha256``.

The schema file is pinned: ``load_schema`` refuses a file whose SHA-256 differs from
``SCHEMA_SHA256``, so an edited schema cannot validate packs until the pin is deliberately moved.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path

from .validator import is_date_time, validate

FORMAT = 'agent-tracer/evidence-pack'
SCHEMA_MAJOR = 0
SCHEMA_VERSION = '0.1'
SCHEMA_PATH = Path(__file__).resolve().parent / 'schemas' / 'evidence-pack-v0.json'
SCHEMA_SHA256 = 'f00331d7109956789a37ef15a982ac54588619acc63f61f79fd150bc86f6c4ac'
# Every released v0 schema, by minor version. A pack may name the hash it was validated against.
RELEASED_SCHEMAS = {'0.1': SCHEMA_SHA256}
CANONICALIZATION = 'agent-tracer-c14n-v0'
_VERSION = re.compile(rf'{SCHEMA_MAJOR}\.(0|[1-9][0-9]*)')  # mirrors the schema_version pattern


class PackError(ValueError):
    """The input could not be read as an evidence pack (unreadable, not JSON, ambiguous JSON)."""


def schema_sha256(path: Path | str = SCHEMA_PATH) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_schema(path: Path | str = SCHEMA_PATH, *, expected_sha256: str | None = SCHEMA_SHA256) -> dict:
    """Read the schema, refusing it when its bytes do not match the pinned hash."""
    raw = Path(path).read_bytes()
    actual = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and actual != expected_sha256:
        raise PackError(f'evidence pack schema {path} has SHA-256 {actual}, expected the pinned {expected_sha256}; '
                        'a schema change must also move SCHEMA_SHA256 and RELEASED_SCHEMAS in backend/evidence/pack.py')
    return json.loads(raw.decode('utf-8'))


def _no_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise PackError(f'duplicate key {key!r}; a pack must be unambiguous')
        out[key] = value
    return out


def _no_constants(name):
    raise PackError(f'{name} is not valid JSON')


def _finite_float(text):
    # json.loads reads a number too large for a double, such as 1e999, as inf without calling
    # parse_constant; it would then pass validation but could never be canonicalized or sealed.
    value = float(text)
    if not math.isfinite(value):
        raise PackError(f'{text} is out of range for a JSON number (it would read as Infinity)')
    return value


def parse_pack(text: str) -> dict:
    """Strict JSON parse: no duplicate keys, no NaN, Infinity or out-of-range number, a top-level object."""
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_no_constants,
                          parse_float=_finite_float)
    except json.JSONDecodeError as exc:
        raise PackError(f'not valid JSON: {exc}') from exc
    if not isinstance(data, dict):
        raise PackError('an evidence pack must be a JSON object')
    return data


def load_pack(path: Path | str) -> dict:
    try:
        text = Path(path).read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as exc:
        raise PackError(f'cannot read {path}: {exc}') from exc
    return parse_pack(text)


def canonical_bytes(pack: dict) -> bytes:
    """``agent-tracer-c14n-v0``: the pack minus ``integrity``, sorted keys, compact separators, UTF-8."""
    body = {k: v for k, v in pack.items() if k != 'integrity'}
    return json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode('utf-8')


def pack_digest(pack: dict) -> str:
    """SHA-256 of the pack's canonical content; goes into ``integrity.content_sha256``."""
    return hashlib.sha256(canonical_bytes(pack)).hexdigest()


def with_digest(pack: dict) -> dict:
    """A copy of the pack with ``integrity.canonicalization`` and ``content_sha256`` filled in."""
    out = copy.deepcopy(pack)
    integrity = dict(out.get('integrity') or {})
    integrity['canonicalization'] = CANONICALIZATION
    integrity['content_sha256'] = pack_digest(out)
    out['integrity'] = integrity
    return out


def _version_errors(pack: dict) -> list[str]:
    version = pack.get('schema_version')
    if not isinstance(version, str):
        return []
    # Only a well-formed v0 version (the schema's own pattern, ASCII digits, no leading zero) can be
    # "newer"; anything else falls through to the schema's pattern error. Comparing by length, then
    # text, avoids int(), which rejects digits like '²' and strings past Python's 4300-digit limit.
    match = _VERSION.fullmatch(version)
    supported = SCHEMA_VERSION.split('.')[1]
    if match and (len(match.group(1)), match.group(1)) > (len(supported), supported):
        return [f'$.schema_version: pack is written for schema {version}; '
                f'this agent-tracer reads up to {SCHEMA_VERSION}']
    errors = []
    declared = pack.get('schema_sha256')
    expected = RELEASED_SCHEMAS.get(version)
    if isinstance(declared, str) and expected and declared != expected:
        errors.append(f'$.schema_sha256: {declared[:16]}… is not the released schema {version} ({expected[:16]}…)')
    return errors


def _when(value):
    if not isinstance(value, str) or not is_date_time(value):
        return None
    # Python 3.10's fromisoformat wants "+00:00" for Z and exactly 6 fractional digits.
    text = re.sub(r'\.([0-9]+)', lambda m: '.' + m.group(1)[:6].ljust(6, '0'), value.upper().replace('Z', '+00:00'))
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _order_errors(items, start: str, end: str, where: str) -> list[str]:
    errors = []
    for i, item in enumerate(items if isinstance(items, list) else []):
        if not isinstance(item, dict):
            continue
        a, b = _when(item.get(start)), _when(item.get(end))
        if a is not None and b is not None and b < a:
            errors.append(f'{where}[{i}].{end}: is earlier than {start}')
    return errors


def _seq_errors(pack: dict) -> list[str]:
    trajectory = pack.get('trajectory') if isinstance(pack.get('trajectory'), dict) else {}
    lists = {'trajectory.prompts': trajectory.get('prompts'), 'trajectory.tool_calls': trajectory.get('tool_calls'),
             'trajectory.edits': trajectory.get('edits'), 'verification': pack.get('verification')}
    errors, seqs = [], {}
    for where, items in lists.items():
        seen = {}
        for i, item in enumerate(items if isinstance(items, list) else []):
            seq = item.get('seq') if isinstance(item, dict) else None
            if isinstance(seq, float) and seq.is_integer():
                seq = int(seq)  # JSON Schema counts 3.0 as the integer 3
            if not isinstance(seq, int) or isinstance(seq, bool):
                continue
            if seq in seen:
                errors.append(f'$.{where}[{i}].seq: {seq} repeats $.{where}[{seen[seq]}].seq')
            else:
                seen[seq] = i
        seqs[where] = seen
    actions = set(seqs['trajectory.tool_calls']) | set(seqs['trajectory.edits']) | set(seqs['verification'])
    for seq, i in sorted(seqs['trajectory.prompts'].items(), key=lambda x: x[1]):
        if seq in actions:
            errors.append(f'$.trajectory.prompts[{i}].seq: {seq} is also used by a tool call, edit or verification run')
    return errors


def _file_errors(pack: dict) -> list[str]:
    change = pack.get('change') if isinstance(pack.get('change'), dict) else {}
    files = change.get('files') if isinstance(change.get('files'), list) else []
    errors, seen = [], {}
    for i, f in enumerate(files):
        if not isinstance(f, dict):
            continue
        if f.get('change_type') == 'renamed' and 'previous_path' not in f:
            errors.append(f'$.change.files[{i}]: a renamed file needs previous_path')
        path = f.get('path')
        if isinstance(path, str):
            if path in seen:
                errors.append(f'$.change.files[{i}].path: {path!r} is listed twice (first at [{seen[path]}])')
            else:
                seen[path] = i
    return errors


def _integrity_errors(pack: dict) -> list[str]:
    integrity = pack.get('integrity')
    if not isinstance(integrity, dict) or not isinstance(integrity.get('content_sha256'), str):
        return []
    try:
        actual = pack_digest(pack)
    except ValueError as exc:  # NaN or Infinity in a pack built in memory
        return [f'$.integrity.content_sha256: content cannot be canonicalized ({exc})']
    if integrity['content_sha256'] != actual:
        return [f'$.integrity.content_sha256: does not match the content ({actual}); '
                'the pack changed after it was sealed']
    return []


def validate_pack(pack, schema: dict | None = None) -> list[str]:
    """All problems with a pack, schema errors first; an empty list means valid."""
    schema = load_schema() if schema is None else schema
    if not isinstance(pack, dict):
        return validate(pack, schema)
    version = _version_errors(pack)
    if version and version[0].startswith('$.schema_version'):
        return version  # newer minor: its new fields would only add noise
    errors = validate(pack, schema) + version
    errors += _seq_errors(pack)
    errors += _order_errors(pack.get('sessions'), 'started_at', 'ended_at', '$.sessions')
    errors += _order_errors(pack.get('verification'), 'started_at', 'finished_at', '$.verification')
    errors += _file_errors(pack)
    errors += _integrity_errors(pack)
    return errors


def is_valid(pack, schema: dict | None = None) -> bool:
    return not validate_pack(pack, schema)
