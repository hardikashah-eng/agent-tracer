"""hil: run HIL tests from an agent loop with one command.

    python -m backend.hil check              # predicted impact and HIL plan for the working tree; no rig time
    python -m backend.hil run [--background] # build, submit, wait and evaluate if the change needs HIL
    python -m backend.hil wait [JOB]         # wait for a submitted job (default: the latest pending one)
    python -m backend.hil status [JOB]       # job list, or one job's current state (polls once)
    python -m backend.hil cancel JOB
    python -m backend.hil gate               # exit 0 if the change is cleared for finishing or pushing
    python -m backend.hil suggest [--llm] [--format md] [--applied REMEDY]   # how to reduce HIL impact

Add --json for machine-readable output, before or after the command. Exit codes are listed in backend/hil/core.py.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import core
from .config import HilError, load_project


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='hil', description='Run HIL tests from an agent loop.')
    parser.add_argument('--json', action='store_true', help='Print JSON instead of a summary')
    parser.add_argument('--cwd', help='Project directory (default: current directory)')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('check', help='Predict impact and plan HIL scope; no rig time')
    run = sub.add_parser('run', help='Build, submit, wait and evaluate if HIL is needed')
    run.add_argument('--background', action='store_true', help='Submit and return a job id immediately')
    run.add_argument('--force', action='store_true', help='Ignore a cached result for this build')
    run.add_argument('--timeout-minutes', type=float, help='How long to wait before returning "pending"')
    wait = sub.add_parser('wait', help='Wait for a job to finish')
    wait.add_argument('job', nargs='?')
    wait.add_argument('--timeout-minutes', type=float)
    status = sub.add_parser('status', help='Show jobs, or poll one job once')
    status.add_argument('job', nargs='?')
    cancel = sub.add_parser('cancel', help='Cancel a job')
    cancel.add_argument('job')
    sub.add_parser('gate', help='Exit 0 if the change is cleared (HIL passed or not required)')
    sug = sub.add_parser('suggest', help='Ranked remedies to reduce HIL impact, optionally with verified LLM patches')
    sug.add_argument('--llm', action='store_true', help='Ask the configured LLM for patches and verify them')
    sug.add_argument('--top', type=int, default=2, help='Suggestions to write patches for (with --llm)')
    sug.add_argument('--max-patches', type=int, default=2, help='Patches to request per suggestion (with --llm)')
    sug.add_argument('--applied', metavar='REMEDY', help='Record that you applied this remedy (for learning)')
    sug.add_argument('--format', choices=('text', 'md'), default='text', help='md: a PR review comment')
    for command in sub.choices.values():  # `hil run --json` works like `hil --json run`
        command.add_argument('--json', action='store_true', default=argparse.SUPPRESS,
                             help='Print JSON instead of a summary')
        command.add_argument('--cwd', default=argparse.SUPPRESS, help='Project directory (default: current directory)')
    args = parser.parse_args(argv)
    try:
        project = load_project(args.cwd)
        if args.command == 'check':
            info = core.check(project)
            out = {'status': 'checked', 'code': 0, 'build': info['build_id'], 'impact': info['impact'], 'plan': info['plan']}
            tasks = '; '.join(f"{t['task']} {t['score']:.2f} {t['tier']} ({', '.join(sorted({f['title'] for f in t['flags']})) or 'no risky pattern'})"
                              for t in info['impact']['tasks']) or 'no runtime task affected'
            plan = info['plan']
            out['summary'] = (f"Build {info['build_id']}: predicted impact {info['impact']['tier']} ({info['impact']['score']:.2f}). "
                              f"{tasks}.\nHIL plan: {plan['tier']}" + (f" — {len(plan['scenarios'])} scenarios x {plan['repetitions']}: "
                              f"{', '.join(plan['scenarios'])}." if plan['hil_required'] else ' — no pre-merge HIL needed.'))
            if plan['hil_required']:
                from ..perf.suggest import suggest_for_diff, top_line
                manifest, profile, calibration = core._inputs(project)
                hint = top_line(suggest_for_diff(info['diff'], manifest, profile, calibration, None,
                                                 core.enclosing_functions(project, info['diff'])))
                if hint:
                    out['summary'] += '\n' + hint
        elif args.command == 'run':
            out = core.run(project, background=args.background, force=args.force, timeout_minutes=args.timeout_minutes)
        elif args.command == 'wait':
            out = core.wait(project, args.job, timeout_minutes=args.timeout_minutes)
        elif args.command == 'status':
            out = core.status(project, args.job)
        elif args.command == 'cancel':
            out = core.cancel(project, args.job)
        elif args.command == 'suggest':
            out = core.suggest(project, llm=args.llm, top=args.top, max_patches=args.max_patches, applied=args.applied)
            if args.format == 'md' and out['status'] == 'suggested':
                from ..perf.suggest import to_markdown
                out['summary'] = to_markdown(out).rstrip()
        else:
            g = core.gate(project)
            out = {**g, 'status': 'cleared' if g['satisfied'] else 'blocked', 'code': 0 if g['satisfied'] else 1,
                   'summary': g['reason']}
    except HilError as exc:
        out = {'status': 'error', 'code': exc.code, 'summary': str(exc)}
    if args.json:
        sys.stdout.write(json.dumps(out, indent=2, default=str) + '\n')
    else:
        stream = sys.stderr if out['status'] == 'error' else sys.stdout
        print(out['summary'], file=stream)
    return out['code']


if __name__ == '__main__':
    raise SystemExit(main())
