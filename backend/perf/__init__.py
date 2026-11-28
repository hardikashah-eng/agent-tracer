"""PERF rule pack: predict HIL impact of agent edits, plan HIL scope, and gate on measured performance.

    from backend.perf import check_session, load_perf_manifest
    report = check_session({'id': 's1', 'events': events}, load_perf_manifest('perf.json'), profile='baseline.json')

See docs/HIL_PERF_GATES.md (rules, events, manifest) and docs/HIL_RUNNER_MCP.md (HIL runner tool spec).
"""
from .check import ENGINE, check_session, check_sessions, to_markdown
from .impact import PATTERNS, hil_plan, score_edits, update_calibration
from .manifest import DEFAULT_PERF_MANIFEST, load_perf_manifest, load_profile
from .stats import compare, next_step

__all__ = ['DEFAULT_PERF_MANIFEST', 'ENGINE', 'PATTERNS', 'check_session', 'check_sessions', 'compare', 'hil_plan',
           'load_perf_manifest', 'load_profile', 'next_step', 'score_edits', 'to_markdown', 'update_calibration']
