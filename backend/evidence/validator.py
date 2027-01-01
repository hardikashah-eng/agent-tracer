"""A small, dependency-free validator for the JSON Schema subset the Evidence Pack schema uses.

Agent Tracer adds no runtime dependency for this, so it cannot rely on the ``jsonschema``
package. The schema is written in JSON Schema draft 2020-12 using only the keywords in
``SUPPORTED_KEYWORDS``; ``check_schema`` refuses any other keyword, so the schema cannot quietly
grow a constraint this validator would ignore. Any draft 2020-12 validator gives the same answer
on valid packs (the test suite cross-checks with ``jsonschema`` when it happens to be installed).

Differences from a full implementation, all deliberate:

- ``$ref`` resolves only local JSON pointers (``#/$defs/name``).
- ``format: date-time`` is asserted (RFC 3339 with a ``Z`` or numeric offset), not just annotated.
- ``pattern`` uses Python ``re.search`` after one translation: an unescaped ``$`` outside a character
  class becomes ``\\Z``. In ECMA-262 (and so in JSON Schema) ``$`` matches only at the end of the
  string, while Python's ``$`` also matches before a final newline, which would let ``"0.1\\n"`` or a
  commit id with a trailing newline through. Schema patterns stick to ASCII classes such as ``[0-9]``
  so the rest means the same in both dialects.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime
from functools import lru_cache

SUPPORTED_KEYWORDS = frozenset({
    '$schema', '$id', '$defs', '$ref', '$comment', 'title', 'description',
    'type', 'properties', 'required', 'additionalProperties', 'patternProperties',
    'items', 'minItems', 'maxItems', 'uniqueItems',
    'enum', 'const', 'pattern', 'minLength', 'maxLength', 'minimum', 'maximum', 'format',
})
SUPPORTED_FORMATS = frozenset({'date-time'})
_TYPES = ('null', 'boolean', 'object', 'array', 'number', 'integer', 'string')
_DATE_TIME = re.compile(
    r'^([0-9]{4})-([0-9]{2})-([0-9]{2})[Tt]([0-9]{2}):([0-9]{2}):([0-9]{2})(\.[0-9]+)?([Zz]|[+-]([0-9]{2}):([0-9]{2}))\Z')


class SchemaError(ValueError):
    """The schema itself uses something this validator does not support."""


def is_date_time(value: str) -> bool:
    """RFC 3339 ``date-time``: real calendar date and clock time, with ``Z`` or a ``±hh:mm`` offset."""
    m = _DATE_TIME.match(value)
    if not m:
        return False
    year, month, day, hour, minute, second = (int(m.group(i)) for i in range(1, 7))
    try:
        datetime(year, month, day, hour, minute, min(second, 59))
    except ValueError:
        return False
    if second > 60:
        return False
    if m.group(9) is not None and (int(m.group(9)) > 23 or int(m.group(10)) > 59):
        return False
    return True


def _type_ok(value, name: str) -> bool:
    if name == 'null':
        return value is None
    if name == 'boolean':
        return isinstance(value, bool)
    if name == 'object':
        return isinstance(value, dict)
    if name == 'array':
        return isinstance(value, list)
    if name == 'string':
        return isinstance(value, str)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    if name == 'integer':
        return isinstance(value, int) or value.is_integer()
    return True  # number


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def _equal(a, b) -> bool:
    """JSON equality: 1 == 1.0, but True != 1."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def _show(value, limit: int = 60) -> str:
    text = _canonical(value)
    return text if len(text) <= limit else text[:limit - 1] + '…'


def ecma_to_python(pattern: str) -> str:
    """Rewrite each ECMA-262 end anchor ``$`` (unescaped, outside ``[...]``) as Python's ``\\Z``.

    Python's ``$`` also matches just before a trailing ``\\n``; ECMA-262's does not (without the ``m``
    flag, which JSON Schema patterns never carry).
    """
    out, i, in_class = [], 0, False
    while i < len(pattern):
        ch = pattern[i]
        if ch == '\\':
            out.append(pattern[i:i + 2])
            i += 2
            continue
        if in_class:
            if ch == ']':
                in_class = False
        elif ch == '[':
            in_class = True
            out.append(ch)
            i += 1
            if pattern[i:i + 1] == '^':
                out.append('^')
                i += 1
            if pattern[i:i + 1] == ']':  # a leading ] is a literal in Python's class syntax
                out.append(']')
                i += 1
            continue
        elif ch == '$':
            out.append('\\Z')
            i += 1
            continue
        out.append(ch)
        i += 1
    return ''.join(out)


@lru_cache(maxsize=256)
def _regex(pattern: str):
    return re.compile(ecma_to_python(pattern))


def check_schema(schema: dict) -> None:
    """Raise SchemaError if the schema uses a keyword, type, format or $ref this validator cannot honour."""
    def walk(node, where):
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            raise SchemaError(f'{where}: a schema must be an object or a boolean')
        unknown = sorted(set(node) - SUPPORTED_KEYWORDS)
        if unknown:
            raise SchemaError(f'{where}: unsupported keyword(s) {", ".join(unknown)}')
        types = node.get('type')
        for t in ([types] if isinstance(types, str) else types or []):
            if t not in _TYPES:
                raise SchemaError(f'{where}: unknown type {t!r}')
        if 'format' in node and node['format'] not in SUPPORTED_FORMATS:
            raise SchemaError(f'{where}: unsupported format {node["format"]!r}')
        if 'pattern' in node:
            _regex(node['pattern'])
        if '$ref' in node:
            _resolve(schema, node['$ref'])
        for key in ('properties', 'patternProperties', '$defs'):
            for name, sub in (node.get(key) or {}).items():
                if key == 'patternProperties':
                    _regex(name)
                walk(sub, f'{where}/{key}/{name}')
        for key in ('additionalProperties', 'items'):
            if key in node:
                walk(node[key], f'{where}/{key}')

    walk(schema, '#')


def _resolve(root: dict, ref: str):
    if not ref.startswith('#/'):
        raise SchemaError(f'only local $ref is supported, got {ref!r}')
    node = root
    for part in ref[2:].split('/'):
        part = part.replace('~1', '/').replace('~0', '~')
        if not isinstance(node, dict) or part not in node:
            raise SchemaError(f'$ref {ref!r} does not resolve')
        node = node[part]
    return node


def _path(parent: str, key) -> str:
    if isinstance(key, int):
        return f'{parent}[{key}]'
    return f'{parent}.{key}' if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*', key) else f'{parent}[{json.dumps(key)}]'


def iter_errors(instance, schema: dict, root: dict | None = None, path: str = '$'):
    """Yield (path, message) for every violation, depth first."""
    root = schema if root is None else root
    if schema is True:
        return
    if schema is False:
        yield path, 'is not allowed here'
        return
    if '$ref' in schema:
        yield from iter_errors(instance, _resolve(root, schema['$ref']), root, path)
    if 'type' in schema:
        types = [schema['type']] if isinstance(schema['type'], str) else schema['type']
        if not any(_type_ok(instance, t) for t in types):
            yield path, f'expected {" or ".join(types)}, got {_show(instance)}'
            return
    if 'const' in schema and not _equal(instance, schema['const']):
        yield path, f'must be {_show(schema["const"])}, got {_show(instance)}'
    if 'enum' in schema and not any(_equal(instance, option) for option in schema['enum']):
        yield path, f'{_show(instance)} is not one of {", ".join(_show(o) for o in schema["enum"])}'
    if isinstance(instance, str):
        if 'minLength' in schema and len(instance) < schema['minLength']:
            yield path, f'is shorter than {schema["minLength"]} character(s)'
        if 'maxLength' in schema and len(instance) > schema['maxLength']:
            yield path, f'is longer than {schema["maxLength"]} characters'
        if 'pattern' in schema and not _regex(schema['pattern']).search(instance):
            yield path, f'{_show(instance)} does not match {schema["pattern"]}'
        if schema.get('format') == 'date-time' and not is_date_time(instance):
            yield path, f'{_show(instance)} is not an RFC 3339 date-time'
    if _type_ok(instance, 'number'):
        if 'minimum' in schema and instance < schema['minimum']:
            yield path, f'{instance} is less than {schema["minimum"]}'
        if 'maximum' in schema and instance > schema['maximum']:
            yield path, f'{instance} is greater than {schema["maximum"]}'
    if isinstance(instance, list):
        if 'minItems' in schema and len(instance) < schema['minItems']:
            yield path, f'needs at least {schema["minItems"]} item(s)'
        if 'maxItems' in schema and len(instance) > schema['maxItems']:
            yield path, f'has more than {schema["maxItems"]} items'
        if schema.get('uniqueItems'):
            for i, item in enumerate(instance):
                if any(_equal(item, earlier) for earlier in instance[:i]):
                    yield _path(path, i), 'duplicates an earlier item'
        if 'items' in schema:
            for i, item in enumerate(instance):
                yield from iter_errors(item, schema['items'], root, _path(path, i))
    if isinstance(instance, dict):
        for name in schema.get('required', []):
            if name not in instance:
                yield path, f'missing required property {name!r}'
        props = schema.get('properties', {})
        patterns = schema.get('patternProperties', {})
        for name, value in instance.items():
            matched = False
            if name in props:
                matched = True
                yield from iter_errors(value, props[name], root, _path(path, name))
            for pattern, sub in patterns.items():
                if _regex(pattern).search(name):
                    matched = True
                    yield from iter_errors(value, sub, root, _path(path, name))
            if not matched and 'additionalProperties' in schema:
                extra = schema['additionalProperties']
                if extra is False:
                    yield path, f'unexpected property {name!r}'
                else:
                    yield from iter_errors(value, extra, root, _path(path, name))


def validate(instance, schema: dict) -> list[str]:
    """Every violation as ``"<path>: <message>"``, in document order; empty when valid."""
    check_schema(schema)
    return [f'{p}: {m}' for p, m in iter_errors(instance, schema)]
