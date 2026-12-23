"""Requirement IDs from commit messages and pull request text, linked into an Evidence Pack (TRC-26).

    from backend.evidence.requirements import make_config, find_ids, commits_from_git, link_pack

    config = make_config(projects=['BRK'])            # built-in formats, only BRK-* Jira-style keys
    find_ids('BRK-12: clamp torque (SWS_Com_00123)', config)   # ['BRK-12', 'SWS_Com_00123']
    linked, report = link_pack(pack, commits=commits_from_git('.', 'origin/main..HEAD'), config=config)

``link_pack`` fills the sections schema v0 already has for this: ``change.commits[].requirement_ids``,
``change.pull_request.requirement_ids``, ``requirements[]``, ``trace_links[]`` (``method: explicit``,
``found_in: commit_message``, ``pr_title`` or ``pr_body``) and one ``REQUIREMENT-IDS`` entry in
``checks[]`` that flags every commit citing no requirement ID. The schema itself is not changed.

Only explicit IDs are found: text that matches one of the configured regexes. Nothing is inferred
from file names, diffs or a requirements tool, and no network is used.
"""
from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .pack import PackError, load_pack, load_schema, validate_pack, with_digest

CHECK_ID = 'REQUIREMENT-IDS'
CHECK_NAME = 'Requirement IDs in commit messages and pull request text'
ENGINE = 'agent-tracer requirement-links'
ENGINE_VERSION = '0.1'
# Same shape as $defs.requirement_id in the pinned schema; a match outside it is reported, not linked.
ID_SHAPE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}')
MAX_MESSAGE = 200000  # $defs.long_text
MAX_TEXT = 4000       # $defs.text

_L = r'(?<![A-Za-z0-9_])'   # an ID never starts inside a longer word ...
_R = r'(?![A-Za-z0-9_])'    # ... or ends inside one
# Built-in formats, in priority order: when two matches overlap, the longer one wins, then the earlier format.
FORMATS = {
    # REQ-123, REQ_BRK_001, REQ-SYS-4.2
    'req': _L + r'REQ[-_][A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*' + _R,
    # AUTOSAR-style and software-requirement prefixes joined by underscores, ending in a number:
    # SWS_Com_00123, SRS_BSW_00005, SWR_BRK_12, SYS_042
    'autosar': _L + r'(?:SWS|SRS|SWR|SYS|SSR|TSR|FSR|HSR|ECUC|PRS|RS)(?:_[A-Za-z][A-Za-z0-9]*)*_[0-9]+' + _R,
    # Prefix-qualified IDs as many DOORS and Polarion setups export them: SYS-SSR-42, BRK-SWR-7
    'doors': _L + r'[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)+-[0-9]+' + _R,
    # Jira issue keys (also Polarion work items, YouTrack, Linear): BRK-123, SWR-101, ELIB-7
    'jira': _L + r'[A-Z][A-Z0-9_]{1,9}-[1-9][0-9]{0,8}' + _R,
}
DEFAULT_FORMATS = ('req', 'autosar', 'doors', 'jira')
# Key-number shapes that are standards, encodings or algorithms, not requirements (UTF-8, SHA-256,
# ISO-26262, CVE-2024-1234). Applied to built-in formats only; replace with ignore_prefixes=[].
DEFAULT_IGNORE = frozenset({
    'AES', 'ANSI', 'ASIL', 'CVE', 'CWE', 'ECMA', 'GPT', 'HTTP', 'IEC', 'IEEE', 'ISO', 'MD', 'RFC', 'RSA', 'SAE',
    'SHA', 'SSL', 'TLS', 'UTF',
})
_MERGE_SUBJECT = re.compile(r'Merge (?:pull request #[0-9]+|branch |remote-tracking branch |tag |[0-9a-f]{7,40} )')


@dataclass(frozen=True)
class IdPattern:
    """One way to recognise a requirement ID. The ID is the ``id`` named group if present, else the match."""
    name: str
    regex: re.Pattern
    builtin: bool = False
    source: str | None = None        # requirements[].source, e.g. "Jira" or "DOORS SRS module"
    uri_template: str | None = None  # requirements[].uri, e.g. "https://jira.example.com/browse/{id}"


@dataclass(frozen=True)
class LinkConfig:
    patterns: tuple[IdPattern, ...]
    ignore_prefixes: frozenset[str] = DEFAULT_IGNORE
    projects: frozenset[str] | None = None  # when set, built-in matches must start with one of these keys
    include_merges: bool = False            # merge commits are not flagged as untagged unless this is set
    strict: bool = False                    # untagged commits fail the check instead of warning


def compile_pattern(spec, *, builtin: bool = False) -> IdPattern:
    """``"REGEX"``, ``"NAME=REGEX"`` or ``{"name", "regex", "source", "uri"}`` → IdPattern; ValueError if unusable."""
    source = uri = None
    if isinstance(spec, dict):
        unknown = set(spec) - {'name', 'regex', 'source', 'uri'}
        if unknown:
            raise ValueError(f'unknown pattern key(s): {", ".join(sorted(unknown))}')
        name, text, source, uri = spec.get('name') or 'custom', spec.get('regex'), spec.get('source'), spec.get('uri')
    elif isinstance(spec, str):
        name, sep, text = spec.partition('=')
        if not sep or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,31}', name):
            name, text = 'custom', spec
    else:
        raise ValueError(f'a pattern is a string or an object, not {type(spec).__name__}')
    if not isinstance(text, str) or not text:
        raise ValueError(f'pattern {name!r} has no regex')
    for label, value in (('source', source), ('uri', uri)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f'pattern {name!r}: {label} must be a non-empty string')
    if uri is not None and '{id}' not in uri:
        raise ValueError(f'pattern {name!r}: uri must contain {{id}}')
    try:
        regex = re.compile(text)
    except re.error as exc:
        raise ValueError(f'pattern {name!r} is not a valid regex: {exc}') from exc
    if regex.search(''):
        raise ValueError(f'pattern {name!r} matches empty text; it would link nothing useful')
    return IdPattern(name, regex, builtin, source, uri)


def make_config(formats=DEFAULT_FORMATS, patterns=(), *, projects=(), ignore_prefixes=None,
                include_merges: bool = False, strict: bool = False) -> LinkConfig:
    """Built-in ``formats`` (names from FORMATS) first, then custom ``patterns``."""
    unknown = [f for f in formats if f not in FORMATS]
    if unknown:
        raise ValueError(f'unknown format(s) {", ".join(unknown)}; choose from {", ".join(FORMATS)}')
    compiled = [compile_pattern({'name': f, 'regex': FORMATS[f]}, builtin=True) for f in dict.fromkeys(formats)]
    compiled += [compile_pattern(p) for p in patterns]
    if not compiled:
        raise ValueError('no requirement ID patterns: enable a format or add a pattern')
    keys = [p for p in projects if p]
    bad = [k for k in keys if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', k)]
    if bad:
        raise ValueError(f'invalid project key(s): {", ".join(bad)}')
    ignore = DEFAULT_IGNORE if ignore_prefixes is None else frozenset(str(k).upper() for k in ignore_prefixes)
    return LinkConfig(tuple(compiled), ignore, frozenset(keys) or None, include_merges, strict)


def load_config(path, *, extra_patterns=(), **overrides) -> LinkConfig:
    """Read ``{"formats", "patterns", "projects", "ignore_prefixes", "include_merges", "strict"}`` from JSON.

    Keyword overrides that are not None win over the file (so CLI flags beat the team file);
    ``extra_patterns`` are added after the file's patterns.
    """
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f'cannot read requirement link config {path}: {exc}') from exc
    if not isinstance(data, dict):
        raise ValueError(f'{path}: the config must be a JSON object')
    known = {'formats', 'patterns', 'projects', 'ignore_prefixes', 'include_merges', 'strict'}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f'{path}: unknown key(s) {", ".join(sorted(unknown))}')
    for key in ('formats', 'patterns', 'projects', 'ignore_prefixes'):
        if key in data and not isinstance(data[key], list):
            raise ValueError(f'{path}: {key} must be a list')
    for key in ('include_merges', 'strict'):
        if key in data and not isinstance(data[key], bool):
            raise ValueError(f'{path}: {key} must be true or false')
    merged = {**data, **{k: v for k, v in overrides.items() if v is not None}}
    return make_config(merged.get('formats', DEFAULT_FORMATS), list(merged.get('patterns', ())) + list(extra_patterns),
                       projects=merged.get('projects', ()), ignore_prefixes=merged.get('ignore_prefixes'),
                       include_merges=merged.get('include_merges', False), strict=merged.get('strict', False))


def _key(rid: str) -> str:
    return re.split(r'[-_]', rid, maxsplit=1)[0]


def scan_text(text, config: LinkConfig) -> tuple[list[tuple[str, IdPattern]], list[str]]:
    """(IDs in order of first appearance with the pattern that found each, matches refused as IDs)."""
    if not isinstance(text, str) or not text:
        return [], []
    found = []
    for rank, pattern in enumerate(config.patterns):
        for m in pattern.regex.finditer(text):
            if m.end() == m.start():
                continue
            span = m.span('id') if 'id' in pattern.regex.groupindex and m.group('id') else m.span()
            found.append((m.start(), -(m.end() - m.start()), rank, span, pattern))
    found.sort(key=lambda f: f[:3])
    # reach: end of the last accepted match. A built-in match that the ignore list or project keys turn
    # down still blocks other built-in matches inside it (no "SWR-7" out of "BRK-SWR-7"), but not custom ones.
    ids, refused, seen, reach, builtin_reach = [], [], set(), 0, 0
    for start, neg_len, _, span, pattern in found:
        if start < reach or (pattern.builtin and start < builtin_reach):
            continue  # overlaps an earlier, longer or higher-priority match
        rid = text[span[0]:span[1]].rstrip('.:/-')
        if pattern.builtin and (_key(rid).upper() in config.ignore_prefixes
                                or (config.projects is not None and _key(rid) not in config.projects)):
            builtin_reach = max(builtin_reach, start - neg_len)
            continue
        reach = start - neg_len
        if not ID_SHAPE.fullmatch(rid):
            if rid and rid not in refused:
                refused.append(rid[:128])
            continue
        if rid not in seen:
            seen.add(rid)
            ids.append((rid, pattern))
    return ids, refused


def find_ids(text, config: LinkConfig) -> list[str]:
    """Requirement IDs cited in ``text``, unique, in order of first appearance."""
    return [rid for rid, _ in scan_text(text, config)[0]]


# --- inputs ---------------------------------------------------------------------------------------------------------

def commits_from_git(repo_dir, rev_range: str) -> list[dict]:
    """Commits in ``rev_range`` (e.g. ``origin/main..HEAD``), oldest first, shaped like ``change.commits[]``.

    Each entry also carries ``parents`` (list of IDs), which link_pack uses to recognise merges and drops.
    """
    if not isinstance(rev_range, str) or not rev_range.strip() or rev_range.startswith('-'):
        raise ValueError('give a revision range such as origin/main..HEAD')
    fmt = '%H%x1f%P%x1f%an%x1f%aI%x1f%B%x1e'
    try:
        proc = subprocess.run(['git', '-C', str(repo_dir), 'log', '--reverse', '--no-color', f'--format={fmt}',
                               rev_range, '--'], capture_output=True, encoding='utf-8', errors='replace',
                              timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f'cannot run git log: {exc}') from exc
    if proc.returncode:
        raise ValueError(f'git log {rev_range} failed: {proc.stderr.strip()[:500]}')
    commits = []
    for record in proc.stdout.split('\x1e'):
        record = record.lstrip('\n')
        if not record:
            continue
        parts = record.split('\x1f')
        if len(parts) != 5 or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', parts[0]):
            raise ValueError('unexpected git log output (a commit message may contain control characters)')
        sha, parents, author, authored_at, message = parts
        commit = {'sha': sha, 'message': message.rstrip('\n')[:MAX_MESSAGE], 'parents': parents.split()}
        if author.strip():
            commit['author'] = author.strip()[:MAX_TEXT]
        if authored_at:
            commit['authored_at'] = authored_at
        commits.append(commit)
    return commits


def pull_request_from_json(data) -> dict:
    """``gh pr view --json number,title,body,url,state,isDraft`` output (or a schema-shaped object) → pull_request."""
    if not isinstance(data, dict):
        raise ValueError('pull request JSON must be an object')
    number = data.get('number')
    if type(number) is not int or number < 1:
        raise ValueError('pull request JSON needs a positive integer "number"')
    pr = {'number': number}
    for key, limit in (('title', MAX_TEXT), ('body', MAX_MESSAGE)):
        if isinstance(data.get(key), str) and data[key]:
            pr[key] = data[key][:limit]
    url = data.get('url')
    if isinstance(url, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9+.-]*:\S+', url) and len(url) <= 2048:
        pr['url'] = url
    state = data.get('state')
    if isinstance(state, str):
        state = state.lower()
        if data.get('isDraft') is True and state == 'open':
            state = 'draft'
        if state in ('draft', 'open', 'closed', 'merged'):
            pr['state'] = state
    return pr


# --- linking --------------------------------------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _subject(message: str) -> str:
    line = (message or '').strip().splitlines()[0] if (message or '').strip() else '(no message)'
    return line if len(line) <= 72 else line[:71] + '…'


def _is_merge(commit: dict, parents: dict) -> bool:
    if commit['sha'] in parents:
        return len(parents[commit['sha']]) > 1
    return bool(_MERGE_SUBJECT.match(commit.get('message') or ''))


def _union(*lists) -> list[str]:
    return list(dict.fromkeys(x for xs in lists for x in (xs or [])))


def link_pack(pack: dict, *, commits=None, pull_request=None, config: LinkConfig | None = None,
              at: str | None = None) -> tuple[dict, dict]:
    """A copy of ``pack`` with requirement IDs linked, and a report of what was found.

    ``commits`` (e.g. from commits_from_git) are added to ``change.commits`` when the pack does not
    list them yet; ``pull_request`` fields replace those in ``change.pull_request``. IDs already in
    the pack are kept. A sealed pack is resealed; a signed pack is refused, since any edit voids it.
    """
    config = config or make_config()
    if not isinstance(pack, dict) or not isinstance(pack.get('change'), dict):
        raise PackError('an evidence pack with a "change" object is needed')
    integrity = pack.get('integrity') if isinstance(pack.get('integrity'), dict) else None
    if integrity and integrity.get('signatures'):
        raise PackError('the pack is signed; link requirement IDs before signing it')
    out = copy.deepcopy(pack)
    change = out['change']

    parents = {}
    listed = change.get('commits') if isinstance(change.get('commits'), list) else []
    known = {c.get('sha') for c in listed if isinstance(c, dict)}
    for c in commits or []:
        if isinstance(c.get('parents'), list):
            parents[c['sha']] = c['parents']
        if c['sha'] not in known:
            known.add(c['sha'])
            listed.append({k: v for k, v in c.items() if k != 'parents'})
    if listed:
        change['commits'] = listed

    if pull_request:
        merged = dict(change.get('pull_request') or {})
        if merged.get('number') not in (None, pull_request['number']):
            merged = {}  # a different PR: do not mix its text with this one
        merged.update(pull_request)
        change['pull_request'] = merged

    links, requirements, refused = [], {}, []

    def note(rid, pattern, kind, ref, found_in):
        requirements.setdefault(rid, pattern)
        links.append({'requirement_id': rid, 'target': {'kind': kind, 'ref': ref}, 'found_in': found_in,
                      'method': 'explicit'})

    rows = []
    for c in listed:
        if not isinstance(c, dict) or not isinstance(c.get('sha'), str):
            continue
        found, bad = scan_text(c.get('message'), config)
        refused += [b for b in bad if b not in refused]
        for rid, pattern in found:
            note(rid, pattern, 'commit', c['sha'], 'commit_message')
        ids = _union(c.get('requirement_ids'), [rid for rid, _ in found])
        if ids:
            c['requirement_ids'] = ids
        merge = _is_merge(c, parents)
        rows.append({'sha': c['sha'], 'subject': _subject(c.get('message')), 'requirement_ids': ids, 'merge': merge,
                     'untagged': not ids and (config.include_merges or not merge)})

    pr_row = None
    pr = change.get('pull_request')
    if isinstance(pr, dict) and type(pr.get('number')) is int:
        pr_row = {'number': pr['number']}
        all_ids = []
        for field, found_in in (('title', 'pr_title'), ('body', 'pr_body')):
            found, bad = scan_text(pr.get(field), config)
            refused += [b for b in bad if b not in refused]
            for rid, pattern in found:
                note(rid, pattern, 'pull_request', str(pr['number']), found_in)
            pr_row[f'{field}_ids'] = [rid for rid, _ in found]
            all_ids += pr_row[f'{field}_ids']
        ids = _union(pr.get('requirement_ids'), all_ids)
        if ids:
            pr['requirement_ids'] = ids
        pr_row['requirement_ids'] = ids

    existing = out.get('requirements') if isinstance(out.get('requirements'), list) else []
    have = {r.get('id') for r in existing if isinstance(r, dict)}
    for rid, pattern in requirements.items():
        if rid in have:
            continue
        entry = {'id': rid}
        if pattern.source:
            entry['source'] = pattern.source
        if pattern.uri_template:
            entry['uri'] = pattern.uri_template.replace('{id}', rid)
        existing.append(entry)
    if existing:
        out['requirements'] = existing

    old_links = out.get('trace_links') if isinstance(out.get('trace_links'), list) else []
    seen = {json.dumps(link, sort_keys=True) for link in old_links}
    for link in links:
        key = json.dumps(link, sort_keys=True)
        if key not in seen:
            seen.add(key)
            old_links.append(link)
    if old_links:
        out['trace_links'] = old_links

    check = build_check(rows, pr_row, refused, config, at=at)
    out['checks'] = [c for c in (out.get('checks') or []) if not (isinstance(c, dict) and c.get('id') == CHECK_ID)]
    out['checks'].append(check)

    if integrity and 'content_sha256' in integrity:
        out = with_digest(out)  # the content changed; a stale digest would read as tampering
    report = {'commits': rows, 'pull_request': pr_row, 'refused': refused, 'check': check,
              'requirement_ids': list(requirements), 'formats': {rid: p.name for rid, p in requirements.items()}}
    return out, report


def scan_commits(commits, pull_request=None, config: LinkConfig | None = None, at: str | None = None) -> dict:
    """The report link_pack would give, without a pack: for CI and for a quick look at a branch."""
    stub = {'change': {'commits': [], **({'pull_request': {}} if pull_request else {})}}
    return link_pack(stub, commits=commits, pull_request=pull_request, config=config, at=at)[1]


def build_check(rows, pr_row, refused, config: LinkConfig, *, at: str | None = None) -> dict:
    checked = [r for r in rows if config.include_merges or not r['merge']]
    untagged = [r for r in rows if r['untagged']]
    check = {'id': CHECK_ID, 'name': CHECK_NAME, 'engine': ENGINE, 'engine_version': ENGINE_VERSION,
             'at': at or _now()}
    findings = []
    pr_ids = (pr_row or {}).get('requirement_ids') or []
    for r in untagged:
        message = f"Commit {r['sha'][:12]} ({r['subject']}) cites no requirement ID"
        if pr_ids:
            message += f"; the pull request cites {', '.join(pr_ids[:5])}"
        findings.append({'severity': 'blocker' if config.strict else 'warning', 'message': message[:MAX_TEXT],
                         'x-commit': r['sha']})
    if pr_row is not None and not pr_ids:
        findings.append({'severity': 'info',
                         'message': f"Pull request #{pr_row['number']} cites no requirement ID in its title or body"})
    if refused:
        findings.append({'severity': 'info', 'message': (
            'Matched text that is not a valid requirement ID was not linked: ' + ', '.join(refused[:10]))[:MAX_TEXT]})
    if not checked:
        check['status'] = 'not_run'
        check['summary'] = 'No commits to check' if not rows else 'Only merge commits; nothing to check'
    elif untagged:
        check['status'] = 'fail' if config.strict else 'warn'
        check['summary'] = f'{len(untagged)} of {len(checked)} commit(s) cite no requirement ID'
    else:
        ids = _union(*(r['requirement_ids'] for r in checked))
        check['status'] = 'pass'
        check['summary'] = (f'All {len(checked)} commit(s) cite a requirement ID: ' + ', '.join(ids[:10])
                            + (f' and {len(ids) - 10} more' if len(ids) > 10 else ''))[:MAX_TEXT]
    if findings:
        check['findings'] = findings
    return check


def format_report(report: dict) -> str:
    """Plain-text report: one line per commit, then the pull request and the check."""
    rows = report['commits']
    tagged = sum(1 for r in rows if r['requirement_ids'])
    lines = [f"{len(rows)} commit(s), {tagged} cite a requirement ID, "
             f"{sum(1 for r in rows if r['untagged'])} untagged"]
    for r in rows:
        ids = ', '.join(r['requirement_ids']) or ('merge' if r['merge'] else '(none)')
        flag = '   <- untagged' if r['untagged'] else ''
        lines.append(f"  {r['sha'][:10]}  {ids:<24} {r['subject']}{flag}")
    pr = report.get('pull_request')
    if pr:
        lines.append(f"PR #{pr['number']}: title {', '.join(pr['title_ids']) or '(none)'}; "
                     f"body {', '.join(pr['body_ids']) or '(none)'}")
    if report['refused']:
        lines.append('not linked (not a valid requirement ID): ' + ', '.join(report['refused'][:10]))
    check = report['check']
    lines.append(f"{check['id']}: {check['status']} — {check['summary']}")
    return '\n'.join(lines)


# --- CLI (`agent-tracer evidence link`) -----------------------------------------------------------------------------

def add_link_parser(sub) -> None:
    p = sub.add_parser('link', help='link requirement IDs from commit messages and PR text into a pack, '
                                    'or report them')
    p.add_argument('--pack', help='evidence pack to fill; without it, only report what was found')
    p.add_argument('-o', '--output', help='write the linked pack here (default: stdout)')
    p.add_argument('--repo-dir', default='.', help='git checkout to read commits from (default: .)')
    p.add_argument('--range', dest='rev_range', metavar='RANGE',
                   help='commits to read, e.g. origin/main..HEAD (default with --pack: the commits it lists)')
    p.add_argument('--pr-json', metavar='FILE',
                   help='pull request as JSON, e.g. from `gh pr view N --json number,title,body,url,state,isDraft`')
    p.add_argument('--pr-number', type=int, help='pull request number (with --pr-title / --pr-body-file)')
    p.add_argument('--pr-title')
    p.add_argument('--pr-body-file', metavar='FILE', help="pull request body from a file ('-' for stdin)")
    p.add_argument('--config', metavar='FILE', help='JSON with formats, patterns, projects, ignore_prefixes, ...')
    p.add_argument('--formats', help=f'comma-separated built-in formats (default: {",".join(DEFAULT_FORMATS)}; '
                                     "'none' for custom patterns only)")
    p.add_argument('--pattern', action='append', default=[], metavar='[NAME=]REGEX',
                   help='extra ID regex; a named group "id" picks the ID out of the match (repeatable)')
    p.add_argument('--project', action='append', default=[], metavar='KEY',
                   help='only accept built-in matches with this key, e.g. BRK (repeatable)')
    p.add_argument('--ignore-prefix', action='append', default=None, metavar='KEY',
                   help='keys never taken as requirements (replaces the default list: UTF, SHA, ISO, CVE, ...)')
    p.add_argument('--include-merges', action='store_true', default=None, help='flag untagged merge commits too')
    p.add_argument('--strict', action='store_true', default=None,
                   help='untagged commits fail the check (exit 1) instead of warning')
    p.add_argument('--at', help='RFC 3339 time for the check (default: now), for reproducible packs')
    p.add_argument('--format', choices=('text', 'json'), default='text', help='report format')


def _config_from_args(args) -> LinkConfig:
    formats = None
    if args.formats is not None:
        formats = [] if args.formats.strip().lower() == 'none' else [f.strip() for f in args.formats.split(',')
                                                                       if f.strip()]
    if args.config:
        return load_config(args.config, extra_patterns=args.pattern, formats=formats,
                           projects=args.project or None, ignore_prefixes=args.ignore_prefix,
                           include_merges=args.include_merges, strict=args.strict)
    return make_config(formats if formats is not None else DEFAULT_FORMATS, args.pattern, projects=args.project,
                       ignore_prefixes=args.ignore_prefix, include_merges=bool(args.include_merges),
                       strict=bool(args.strict))


def _pull_request_from_args(args):
    pr = None
    if args.pr_json:
        try:
            pr = pull_request_from_json(json.loads(Path(args.pr_json).read_text(encoding='utf-8')))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f'cannot read {args.pr_json}: {exc}') from exc
    if args.pr_number is not None or args.pr_title is not None or args.pr_body_file is not None:
        number = args.pr_number if args.pr_number is not None else (pr or {}).get('number')
        if number is None:
            raise ValueError('--pr-title and --pr-body-file need --pr-number (or --pr-json)')
        fields = {'number': number}
        if args.pr_title is not None:
            fields['title'] = args.pr_title
        if args.pr_body_file is not None:
            try:
                fields['body'] = (sys.stdin.read() if args.pr_body_file == '-'
                                  else Path(args.pr_body_file).read_text(encoding='utf-8'))
            except (OSError, UnicodeDecodeError) as exc:
                raise ValueError(f'cannot read {args.pr_body_file}: {exc}') from exc
        pr = pull_request_from_json({**(pr or {}), **fields})
    return pr


def run_link(args) -> int:
    """Exit 0 when the check passes or warns, 1 when it fails or the linked pack is invalid, 2 on bad input."""
    try:
        config = _config_from_args(args)
        pull_request = _pull_request_from_args(args)
        pack = load_pack(args.pack) if args.pack else None
        commits = None
        if args.rev_range:
            commits = commits_from_git(args.repo_dir, args.rev_range)
        elif pack is None:
            raise ValueError('give --range (commits to read) or --pack (a pack that lists its commits)')
        if pack is None:
            report = scan_commits(commits, pull_request, config, at=args.at)
            linked = None
        else:
            linked, report = link_pack(pack, commits=commits, pull_request=pull_request, config=config, at=args.at)
    except (ValueError, PackError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    failed = report['check']['status'] == 'fail'
    if linked is None:
        print(json.dumps(report, indent=2) if args.format == 'json' else format_report(report))
        return 1 if failed else 0
    errors = validate_pack(linked, load_schema())
    text = json.dumps(linked, indent=2, ensure_ascii=False) + '\n'
    if args.output:
        Path(args.output).write_text(text, encoding='utf-8')
    else:
        sys.stdout.write(text)
    print(json.dumps(report, indent=2) if args.format == 'json' else format_report(report), file=sys.stderr)
    for e in errors:
        print(f'  invalid: {e}', file=sys.stderr)
    return 1 if failed or errors else 0
