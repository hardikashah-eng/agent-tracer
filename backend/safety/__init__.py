"""ISO 26262 rule pack: evidence checks for agent-written changes to safety-related code.

    from backend.safety import check_session, load_manifest
    report = check_session({'id': 's1', 'events': events}, load_manifest('safety.json'))

See docs/ISO26262_RULE_PACK.md for the instrumentation contract and rules.
"""
from .extract import extract, parse_diff
from .manifest import DEFAULT_MANIFEST, classify_path, load_manifest
from .preflight import preflight
from .report import ENGINE, check_session, check_sessions, to_markdown, trace_digest
from .requirements import Baseline, from_jira, load_baseline

__all__ = ['Baseline', 'DEFAULT_MANIFEST', 'ENGINE', 'check_session', 'check_sessions', 'classify_path', 'extract',
           'from_jira', 'load_baseline', 'load_manifest', 'parse_diff', 'preflight', 'to_markdown', 'trace_digest']
