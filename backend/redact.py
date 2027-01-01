"""Redact secrets from trace payloads before they are stored or broadcast.

Modes (AGENT_TRACER_REDACT): `secrets` (default) masks credentials by pattern and by field
name; `strict` also masks e-mail addresses, IPv4 addresses and card numbers; `off` stores
payloads as sent. Redaction is one-way: the original value never reaches SQLite or the UI.
"""
import os
import re

REDACTED = '[REDACTED:{}]'
MODES = ('off', 'secrets', 'strict')

# (kind, pattern, group to mask: 0 = whole match). Order matters: specific before generic.
SECRET_PATTERNS = [
    ('private_key', re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----'), 0),
    ('anthropic_key', re.compile(r'\bsk-ant-[A-Za-z0-9_\-]{20,}'), 0),
    ('openai_key', re.compile(r'\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{20,}'), 0),
    ('aws_access_key', re.compile(r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b'), 0),
    ('github_token', re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b'), 0),
    ('gitlab_token', re.compile(r'\bglpat-[A-Za-z0-9_\-]{20,}'), 0),
    ('slack_token', re.compile(r'\bxox[abprs]-[A-Za-z0-9-]{10,}'), 0),
    ('google_api_key', re.compile(r'\bAIza[0-9A-Za-z_\-]{35}\b'), 0),
    ('stripe_key', re.compile(r'\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b'), 0),
    ('huggingface_token', re.compile(r'\bhf_[A-Za-z0-9]{30,}\b'), 0),
    ('jwt', re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}'), 0),
    ('bearer_token', re.compile(r'(?i)\bbearer\s+([A-Za-z0-9._~+/=-]{16,})'), 1),
    ('basic_auth', re.compile(r'(?i)\bbasic\s+([A-Za-z0-9+/]{16,}={0,2})'), 1),
    ('url_password', re.compile(r'\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s:/@]+:([^\s@/]+)@'), 1),
    # A quoted value after a secret-named key: the whole literal, up to the closing quote.
    ('assigned_secret', re.compile(
        r'(?i)\b(?:api[_-]?key|secret(?:[_-]?key)?|client[_-]?secret|password|passwd|pwd|access[_-]?token|'
        r'auth[_-]?token|refresh[_-]?token|token)["\']?\s*[:=]\s*(["\'])([^"\'\s]{8,})\1'), 2),
    ('assigned_secret', re.compile(
        r'(?i)\b(?:api[_-]?key|secret(?:[_-]?key)?|client[_-]?secret|password|passwd|pwd|access[_-]?token|'
        r'auth[_-]?token|refresh[_-]?token|token)["\']?\s*[:=]\s*["\']?'
        # Secret-looking values only: 8+ chars with a digit and no dots, brackets or parentheses,
        # so code such as `password = os.environ["PW"]` or `token = get_token()` stays readable.
        r'((?=[A-Za-z_\-+/=~!@#$%^*]*\d)[A-Za-z0-9_\-+/=~!@#$%^*]{8,})'), 1),
]
STRICT_PATTERNS = [
    ('email', re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b'), 0),
    ('ipv4', re.compile(r'\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b'), 0),
]
CARD = re.compile(r'\b(?:\d[ -]?){13,19}\b')

SECRET_FIELDS = {
    'api_key', 'apikey', 'api-key', 'x-api-key', 'authorization', 'proxy-authorization', 'password', 'passwd',
    'secret', 'client_secret', 'access_token', 'refresh_token', 'id_token', 'session_token', 'auth_token',
    'private_key', 'x-tracer-token', 'cookie', 'set-cookie', 'aws_secret_access_key', 'aws_session_token',
}
SECRET_FIELD_SUFFIXES = ('_secret', '_password', '_api_key', '_apikey', '_private_key', '_access_token')
# Names compared with `_` read as `-`, so `set_cookie` and `x_api_key` match like their header spellings.
_DASHED_SECRET_FIELDS = frozenset(name.replace('_', '-') for name in SECRET_FIELDS)


def _is_secret_name(name):
    return name.replace('_', '-') in _DASHED_SECRET_FIELDS or name.replace('-', '_').endswith(SECRET_FIELD_SUFFIXES)


def configured_mode(env=None):
    env = os.environ if env is None else env
    mode = (env.get('AGENT_TRACER_REDACT') or 'secrets').strip().lower()
    if mode not in MODES:
        raise ValueError(f'AGENT_TRACER_REDACT must be one of {", ".join(MODES)}')
    return mode


def _luhn(digits):
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def redact_text(text, mode='secrets'):
    """Return (text, count) with matching secrets replaced."""
    if mode == 'off' or not isinstance(text, str) or not text:
        return text, 0
    count = 0
    patterns = SECRET_PATTERNS + (STRICT_PATTERNS if mode == 'strict' else [])
    for kind, pattern, group in patterns:
        def mask(match, kind=kind, group=group):
            nonlocal count
            if group == 0:
                count += 1
                return REDACTED.format(kind)
            value = match.group(group)
            if value.startswith('[REDACTED:'):
                return match.group(0)
            count += 1
            start, end = match.span(group)
            whole = match.group(0)
            offset = match.start()
            return whole[:start - offset] + REDACTED.format(kind) + whole[end - offset:]
        text = pattern.sub(mask, text)
    if mode == 'strict':
        def card(match):
            nonlocal count
            digits = re.sub(r'\D', '', match.group(0))
            if 13 <= len(digits) <= 19 and _luhn(digits):
                count += 1
                return REDACTED.format('card_number')
            return match.group(0)
        text = CARD.sub(card, text)
    return text, count


def is_secret_field(key):
    if not isinstance(key, str):
        return False
    k = key.strip().lower()
    # OpenTelemetry flattens headers and RPC metadata into dotted attribute names
    # (`http.request.header.cookie`, `rpc.grpc.request.metadata.authorization`): check the last segment too.
    return _is_secret_name(k) or _is_secret_name(k.rsplit('.', 1)[-1].strip())


def _mask_secret_field(value, mode, _depth=0):
    """Return (value, count) with every string under a secret-named key masked.

    A secret field may hold a list (Node's `set-cookie` header, multi-valued headers) or an object
    (`{"password": {"current": ..., "previous": ...}}`); each string inside is masked, however deep.
    Numbers, booleans, null and empty strings are kept, as for a plain secret field.
    """
    if _depth > 64:
        return value, 0
    if isinstance(value, str):
        if value and not value.startswith('[REDACTED:'):
            return REDACTED.format('field'), 1
        return redact_text(value, mode)  # empty or already masked: only pattern-match what is left
    if isinstance(value, dict):
        out, count = {}, 0
        for key, item in value.items():
            out[key], n = _mask_secret_field(item, mode, _depth + 1)
            count += n
        return out, count
    if isinstance(value, list):
        out, count = [], 0
        for item in value:
            item, n = _mask_secret_field(item, mode, _depth + 1)
            out.append(item)
            count += n
        return out, count
    return value, 0


def redact_value(value, mode='secrets', _depth=0):
    """Return (value, count) for any JSON-like value; containers are rebuilt, not mutated."""
    if mode == 'off':
        return value, 0
    if _depth > 64:
        return value, 0
    if isinstance(value, str):
        return redact_text(value, mode)
    if isinstance(value, dict):
        out, count = {}, 0
        for key, item in value.items():
            if is_secret_field(key) and isinstance(item, (str, dict, list)):
                out[key], n = _mask_secret_field(item, mode, _depth + 1)
                count += n
                continue
            out[key], n = redact_value(item, mode, _depth + 1)
            count += n
        return out, count
    if isinstance(value, (list, tuple)):  # a tuple is stored as a JSON array, so it is redacted like one
        out, count = [], 0
        for item in value:
            item, n = redact_value(item, mode, _depth + 1)
            out.append(item)
            count += n
        return out, count
    return value, 0


def redact_events(events, mode='secrets'):
    """Redact payloads and error details of already-built events (imports); returns (events, count)."""
    total = 0
    result = []
    for event in events:
        payload, n = redact_value(event.get('payload', {}), mode)
        changes = {'payload': payload}
        if 'error' in event:
            # Imported failures carry tool output in error.message, which can hold credentials.
            changes['error'], m = redact_value(event['error'], mode)
            n += m
        if n:
            event = dict(event, **changes, redacted=n)
            total += n
        result.append(event)
    return result, total
