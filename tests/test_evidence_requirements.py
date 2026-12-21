"""TRC-26: requirement IDs from commit messages and PR text, linked into an Evidence Pack."""
import copy
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from backend import cli
from backend.evidence import load_pack, validate_pack, with_digest
from backend.evidence.__main__ import main as evidence_cli
from backend.evidence.pack import PackError
from backend.evidence.requirements import (
    CHECK_ID,
    DEFAULT_IGNORE,
    FORMATS,
    commits_from_git,
    compile_pattern,
    find_ids,
    format_report,
    link_pack,
    load_config,
    make_config,
    pull_request_from_json,
    scan_commits,
    scan_text,
)

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / 'examples' / 'evidence'
AT = '2026-12-21T12:00:00Z'
SHA1, SHA2, SHA3, SHA4 = ('1' * 40, '2' * 40, '3' * 40, '4' * 40)
needs_git = pytest.mark.skipif(shutil.which('git') is None, reason='git is not installed')


def ids(text, **kw):
    return find_ids(text, make_config(**kw))


def commit(sha, message, parents=None):
    c = {'sha': sha, 'message': message}
    if parents is not None:
        c['parents'] = parents
    return c


def minimal():
    return load_pack(SAMPLES / 'minimal.json')


# --- parser: built-in formats ----------------------------------------------------------------------------------------

@pytest.mark.parametrize('text, expected', [
    ('BRK-123: clamp torque', ['BRK-123']),                       # Jira key
    ('Fixes ELIB-7 and PROJ_X-42', ['ELIB-7', 'PROJ_X-42']),      # Polarion-style, underscore in key
    ('Implements REQ-123', ['REQ-123']),
    ('REQ_BRK_001 and REQ-SYS-4.2.', ['REQ_BRK_001', 'REQ-SYS-4.2']),
    ('SWS_Com_00123, SRS_BSW_00005', ['SWS_Com_00123', 'SRS_BSW_00005']),   # AUTOSAR
    ('per SWR_BRK_12 and SYS_042', ['SWR_BRK_12', 'SYS_042']),
    ('Satisfies SYS-SSR-42 (DOORS) and BRK-SWR-7', ['SYS-SSR-42', 'BRK-SWR-7']),
    ('SWR-101', ['SWR-101']),
])
def test_builtin_formats(text, expected):
    assert ids(text) == expected


def test_ids_keep_first_appearance_order_and_are_unique():
    assert ids('BRK-2 then BRK-1, again BRK-2 and REQ-9') == ['BRK-2', 'BRK-1', 'REQ-9']


@pytest.mark.parametrize('text', [
    'abcBRK-12', 'BRK-12abc', 'brk-12', 'BRK-0', 'B-12', 'BRK_12x', 'SYS_CALL', 'TOOLONGPROJECTKEY-1',
    'SWR_BRK', 'BRK-', '-12',
])
def test_text_that_is_not_an_id(text):
    assert ids(text) == []


@pytest.mark.parametrize('text, expected', [
    ('[BRK-12] fix', ['BRK-12']),
    ('(BRK-12)', ['BRK-12']),
    ('Refs: BRK-12, BRK-13', ['BRK-12', 'BRK-13']),
    ('https://jira.example.com/browse/BRK-77?focus=1', ['BRK-77']),
    ('feature/BRK-12-clamp', ['BRK-12']),
    ('"BRK-12"', ['BRK-12']),
    ('BRK-12.', ['BRK-12']),
])
def test_ids_inside_punctuation_and_urls(text, expected):
    assert ids(text) == expected


def test_standards_and_encodings_are_not_requirements():
    text = 'UTF-8, SHA-256, ISO-26262, IEC-61508, CVE-2024-1234, RFC-3339, ASIL-D, TLS-13, MD-5'
    assert ids(text) == []
    assert 'UTF-8' in ids(text, ignore_prefixes=[])
    assert ids('utf-8 sha-256') == []


def test_ignore_prefixes_are_case_insensitive_and_replaceable():
    assert ids('OPS-1 BRK-2', ignore_prefixes=['ops']) == ['BRK-2']
    assert ids('UTF-8 OPS-1', ignore_prefixes=['OPS']) == ['UTF-8']
    assert 'CVE' in DEFAULT_IGNORE


def test_project_keys_restrict_builtin_matches():
    assert ids('BRK-1 OPS-2 REQ-3', projects=['BRK', 'REQ']) == ['BRK-1', 'REQ-3']
    assert ids('SWS_Com_00123 BRK-1', projects=['SWS']) == ['SWS_Com_00123']
    # A turned-down built-in match does not leave a partial ID behind ...
    assert ids('BRK-SWR-7', projects=['SWR']) == []
    assert ids('see CVE-2024-1234') == []
    with pytest.raises(ValueError, match='project key'):
        make_config(projects=['BR K'])


def test_overlapping_matches_keep_the_longest_id():
    found, _ = scan_text('see BRK-SWR-7 and REQ-12', make_config())
    assert [(rid, p.name) for rid, p in found] == [('BRK-SWR-7', 'doors'), ('REQ-12', 'req')]


def test_formats_can_be_chosen():
    assert ids('BRK-1 REQ-2 SWS_Com_00001', formats=['req']) == ['REQ-2']
    assert ids('BRK-1 REQ-2', formats=['jira']) == ['BRK-1', 'REQ-2']
    with pytest.raises(ValueError, match='unknown format'):
        make_config(['jira', 'doors-next'])
    with pytest.raises(ValueError, match='no requirement ID patterns'):
        make_config([])


def test_empty_or_missing_text():
    config = make_config()
    assert find_ids('', config) == find_ids(None, config) == []


# --- parser: custom patterns -----------------------------------------------------------------------------------------

def test_custom_pattern_with_named_group_and_name():
    config = make_config([], ['dng=DNG[ #](?P<id>[0-9]{4,})', r'TC-[0-9]+'])
    assert find_ids('DNG 12345 and DNG#67890, TC-7', config) == ['12345', '67890', 'TC-7']
    assert [p.name for p in config.patterns] == ['dng', 'custom']


def test_custom_patterns_skip_the_builtin_filters():
    config = make_config(['jira'], ['ISO-[0-9]+'], projects=['BRK'])
    assert find_ids('ISO-26262 BRK-1 OPS-2', config) == ['ISO-26262', 'BRK-1']


def test_custom_pattern_objects_carry_source_and_uri():
    p = compile_pattern({'name': 'jira', 'regex': 'BRK-[0-9]+', 'source': 'Jira',
                         'uri': 'https://jira.example.com/browse/{id}'})
    assert (p.name, p.source, p.uri_template) == ('jira', 'Jira', 'https://jira.example.com/browse/{id}')


@pytest.mark.parametrize('spec, message', [
    ('BRK-[0-9', 'not a valid regex'),
    ('x*', 'matches empty text'),
    ('', 'has no regex'),
    ({'regex': 'A-1', 'uri': 'https://example.com/'}, 'must contain'),
    ({'regex': 'A-1', 'colour': 'red'}, 'unknown pattern key'),
    ({'regex': 'A-1', 'source': ''}, 'non-empty'),
    (42, 'a string or an object'),
])
def test_bad_patterns_are_refused(spec, message):
    with pytest.raises(ValueError, match=message):
        compile_pattern(spec)


def test_a_regex_containing_equals_is_not_mistaken_for_a_name():
    assert compile_pattern('(?P<id>KEY=[0-9]+)').name == 'custom'
    assert find_ids('KEY=12', make_config([], ['(?P<id>KEY=[0-9]+)'])) == []  # '=' is not allowed in an ID


def test_matches_outside_the_schema_id_shape_are_refused_not_linked():
    config = make_config([], ['Requirement (?P<id>[A-Z]+ [0-9]+)', 'OK-[0-9]+'])
    found, refused = scan_text('Requirement AB 12 and OK-1', config)
    assert [rid for rid, _ in found] == ['OK-1']
    assert refused == ['AB 12']


# --- config file -----------------------------------------------------------------------------------------------------

def test_config_file_and_overrides(tmp_path):
    path = tmp_path / 'links.json'
    path.write_text(json.dumps({'formats': ['jira'], 'projects': ['BRK'], 'strict': True,
                                'patterns': [{'name': 'dng', 'regex': 'DNG-(?P<id>[0-9]+)', 'source': 'DOORS Next'}]}))
    config = load_config(path)
    assert config.strict and config.projects == frozenset({'BRK'})
    assert find_ids('BRK-1 OPS-2 DNG-55', config) == ['BRK-1', '55']
    config = load_config(path, projects=['OPS'], strict=False, extra_patterns=['TC-[0-9]+'])
    assert not config.strict
    assert find_ids('BRK-1 OPS-2 TC-3', config) == ['OPS-2', 'TC-3']


@pytest.mark.parametrize('content, message', [
    ('{"formats": ["jira"], "colour": 1}', 'unknown key'),
    ('{"formats": "jira"}', 'must be a list'),
    ('{"strict": "yes"}', 'true or false'),
    ('[]', 'JSON object'),
    ('{not json', 'cannot read'),
])
def test_bad_config_files(tmp_path, content, message):
    path = tmp_path / 'links.json'
    path.write_text(content)
    with pytest.raises(ValueError, match=message):
        load_config(path)


# --- linking into a pack ---------------------------------------------------------------------------------------------

def test_link_fills_commits_requirements_trace_links_and_a_check():
    commits = [commit(SHA1, 'BRK-12: clamp torque\n\nAlso SWS_Com_00123.', [SHA4]),
               commit(SHA2, 'Fix typo in README', [SHA1])]
    pr = {'number': 7, 'title': 'BRK-12: clamp brake torque', 'body': 'Implements REQ-9.\n\nRefs BRK-12'}
    pack, report = link_pack(minimal(), commits=commits, pull_request=pr, at=AT)
    assert validate_pack(pack) == []
    change = pack['change']
    assert [c.get('requirement_ids') for c in change['commits']] == [['BRK-12', 'SWS_Com_00123'], None]
    assert all('parents' not in c for c in change['commits'])
    assert change['pull_request']['requirement_ids'] == ['BRK-12', 'REQ-9']
    assert [r['id'] for r in pack['requirements']] == ['BRK-12', 'SWS_Com_00123', 'REQ-9']
    assert pack['trace_links'] == [
        {'requirement_id': 'BRK-12', 'target': {'kind': 'commit', 'ref': SHA1}, 'found_in': 'commit_message',
         'method': 'explicit'},
        {'requirement_id': 'SWS_Com_00123', 'target': {'kind': 'commit', 'ref': SHA1},
         'found_in': 'commit_message', 'method': 'explicit'},
        {'requirement_id': 'BRK-12', 'target': {'kind': 'pull_request', 'ref': '7'}, 'found_in': 'pr_title',
         'method': 'explicit'},
        {'requirement_id': 'REQ-9', 'target': {'kind': 'pull_request', 'ref': '7'}, 'found_in': 'pr_body',
         'method': 'explicit'},
        {'requirement_id': 'BRK-12', 'target': {'kind': 'pull_request', 'ref': '7'}, 'found_in': 'pr_body',
         'method': 'explicit'},
    ]
    check = pack['checks'][-1]
    assert check['id'] == CHECK_ID and check['status'] == 'warn' and check['at'] == AT
    assert check['summary'] == '1 of 2 commit(s) cite no requirement ID'
    [finding] = check['findings']
    assert finding['severity'] == 'warning' and finding['x-commit'] == SHA2
    assert 'Fix typo in README' in finding['message'] and 'the pull request cites BRK-12, REQ-9' in finding['message']
    assert report['requirement_ids'] == ['BRK-12', 'SWS_Com_00123', 'REQ-9']
    assert report['formats'] == {'BRK-12': 'jira', 'SWS_Com_00123': 'autosar', 'REQ-9': 'req'}
    assert [r['untagged'] for r in report['commits']] == [False, True]


def test_every_commit_tagged_passes():
    pack, _ = link_pack(minimal(), commits=[commit(SHA1, 'BRK-1 a'), commit(SHA2, 'BRK-2 b')], at=AT)
    check = pack['checks'][-1]
    assert check['status'] == 'pass' and 'findings' not in check
    assert check['summary'] == 'All 2 commit(s) cite a requirement ID: BRK-1, BRK-2'


def test_strict_turns_untagged_commits_into_a_failure():
    pack, report = link_pack(minimal(), commits=[commit(SHA1, 'untagged')], config=make_config(strict=True), at=AT)
    check = pack['checks'][-1]
    assert check['status'] == 'fail' and check['findings'][0]['severity'] == 'blocker'
    assert validate_pack(pack) == []


def test_merge_commits_are_not_flagged_unless_asked():
    commits = [commit(SHA1, 'BRK-1 work', [SHA4]),
               commit(SHA2, 'Merge branch main into feature', [SHA1, SHA4]),
               commit(SHA3, "Merge pull request #12 from org/feature")]          # no parents known: by subject
    _, report = link_pack(minimal(), commits=commits, at=AT)
    assert [r['merge'] for r in report['commits']] == [False, True, True]
    assert report['check']['status'] == 'pass'
    _, report = link_pack(minimal(), commits=commits, config=make_config(include_merges=True), at=AT)
    assert report['check']['status'] == 'warn' and len(report['check']['findings']) == 2


def test_only_merges_or_no_commits_is_not_run():
    _, report = link_pack(minimal(), commits=[commit(SHA1, 'Merge x', [SHA2, SHA3])], at=AT)
    assert report['check']['status'] == 'not_run'
    assert report['check']['summary'] == 'Only merge commits; nothing to check'
    pack, report = link_pack(minimal(), at=AT)
    assert report['check']['status'] == 'not_run' and validate_pack(pack) == []
    assert 'commits' not in pack['change']


def test_pull_request_without_ids_is_reported():
    _, report = link_pack(minimal(), commits=[commit(SHA1, 'BRK-1')], pull_request={'number': 3, 'title': 'Tidy'},
                          at=AT)
    assert report['check']['status'] == 'pass'
    assert report['check']['findings'] == [
        {'severity': 'info', 'message': 'Pull request #3 cites no requirement ID in its title or body'}]


def test_refused_matches_are_reported_as_info():
    config = make_config(['jira'], ['Requirement (?P<id>[A-Z]+ [0-9]+)'])
    pack, report = link_pack(minimal(), commits=[commit(SHA1, 'BRK-1, Requirement AB 12')], config=config, at=AT)
    assert report['refused'] == ['AB 12']
    assert any('AB 12' in f['message'] for f in report['check']['findings'])
    assert validate_pack(pack) == []


def test_existing_pack_content_is_kept_and_linking_is_idempotent():
    pack = load_pack(SAMPLES / 'full.json')
    before = copy.deepcopy(pack)
    linked, _ = link_pack(pack, at=AT)
    assert pack == before  # the input is not modified
    assert validate_pack(linked) == []
    assert [r['id'] for r in linked['requirements']] == ['SWR-101']
    assert linked['requirements'][0] == before['requirements'][0]
    assert linked['trace_links'] == before['trace_links']  # the same three links, none duplicated
    assert [c['id'] for c in linked['checks']] == ['TRACE', 'VERIF-AFTER-EDIT', 'TEST-TAMPER', CHECK_ID]
    again, _ = link_pack(linked, at=AT)
    assert again == linked


def test_ids_already_in_the_pack_count_as_tagged():
    pack = minimal()
    pack['change']['commits'] = [{'sha': SHA1, 'message': 'no id here', 'requirement_ids': ['MANUAL-1']}]
    linked, report = link_pack(pack, at=AT)
    assert linked['change']['commits'][0]['requirement_ids'] == ['MANUAL-1']
    assert report['check']['status'] == 'pass'
    assert 'trace_links' not in linked  # nothing was found in text, so nothing new is claimed


def test_commits_already_listed_are_not_duplicated():
    pack = minimal()
    pack['change']['commits'] = [{'sha': SHA1, 'message': 'BRK-1 from the recorder'}]
    linked, _ = link_pack(pack, commits=[commit(SHA1, 'BRK-1 from git', [SHA4]), commit(SHA2, 'BRK-2', [SHA1])],
                          at=AT)
    assert [c['message'] for c in linked['change']['commits']] == ['BRK-1 from the recorder', 'BRK-2']


def test_pull_request_fields_replace_only_the_same_pr():
    pack = minimal()
    pack['change']['pull_request'] = {'number': 5, 'title': 'BRK-5 old', 'url': 'https://example.com/pr/5'}
    linked, _ = link_pack(pack, pull_request={'number': 5, 'body': 'REQ-1'}, at=AT)
    pr = linked['change']['pull_request']
    assert pr['url'] == 'https://example.com/pr/5' and pr['requirement_ids'] == ['BRK-5', 'REQ-1']
    linked, _ = link_pack(pack, pull_request={'number': 6, 'title': 'OPS-6'}, at=AT)
    assert linked['change']['pull_request'] == {'number': 6, 'title': 'OPS-6', 'requirement_ids': ['OPS-6']}


def test_requirements_get_source_and_uri_from_their_pattern():
    config = make_config([], [{'name': 'jira', 'regex': 'BRK-[0-9]+', 'source': 'Jira',
                               'uri': 'https://jira.example.com/browse/{id}'}])
    pack, _ = link_pack(minimal(), commits=[commit(SHA1, 'BRK-4')], config=config, at=AT)
    assert pack['requirements'] == [{'id': 'BRK-4', 'source': 'Jira', 'uri': 'https://jira.example.com/browse/BRK-4'}]
    assert validate_pack(pack) == []


def test_a_sealed_pack_is_resealed_and_a_signed_one_refused():
    sealed = with_digest(minimal())
    linked, _ = link_pack(sealed, commits=[commit(SHA1, 'BRK-1')], at=AT)
    assert linked['integrity']['content_sha256'] != sealed['integrity']['content_sha256']
    assert validate_pack(linked) == []
    signed = copy.deepcopy(sealed)
    signed['integrity']['signatures'] = [{'key_id': 'k', 'algorithm': 'ed25519', 'value': 'x', 'signed_at': AT}]
    with pytest.raises(PackError, match='signed'):
        link_pack(signed)
    with pytest.raises(PackError, match='change'):
        link_pack({'format': 'x'})


def test_long_subjects_are_shortened_in_findings():
    _, report = link_pack(minimal(), commits=[commit(SHA1, 'x' * 500)], at=AT)
    assert report['commits'][0]['subject'] == 'x' * 71 + '…'
    _, report = link_pack(minimal(), commits=[commit(SHA2, '')], at=AT)
    assert report['commits'][0]['subject'] == '(no message)'


def test_scan_commits_and_text_report():
    report = scan_commits([commit(SHA1, 'BRK-1 a', [SHA4]), commit(SHA2, 'b', [SHA1])],
                          {'number': 9, 'title': 'BRK-1', 'body': 'nothing'}, make_config(), at=AT)
    text = format_report(report)
    assert '2 commit(s), 1 cite a requirement ID, 1 untagged' in text
    assert '<- untagged' in text and 'PR #9: title BRK-1; body (none)' in text
    assert text.endswith('REQUIREMENT-IDS: warn — 1 of 2 commit(s) cite no requirement ID')


# --- inputs ----------------------------------------------------------------------------------------------------------

def test_pull_request_from_gh_json():
    gh = {'number': 41, 'title': 'BRK-1', 'body': '', 'url': 'https://github.com/o/r/pull/41', 'state': 'OPEN',
          'isDraft': True, 'author': {'login': 'x'}}
    assert pull_request_from_json(gh) == {'number': 41, 'title': 'BRK-1', 'url': 'https://github.com/o/r/pull/41',
                                          'state': 'draft'}
    assert pull_request_from_json({'number': 2, 'state': 'MERGED', 'url': 'not a url'}) == {'number': 2,
                                                                                            'state': 'merged'}
    assert pull_request_from_json({'number': 3, 'body': 'x' * 300000})['body'] == 'x' * 200000
    for bad in ({}, {'number': 0}, {'number': '4'}, {'number': True}, []):
        with pytest.raises(ValueError):
            pull_request_from_json(bad)


def git(repo, *args, **kw):
    env = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_AUTHOR_NAME': 'Dev', 'GIT_AUTHOR_EMAIL': 'dev@example.com',
           'GIT_COMMITTER_NAME': 'Dev', 'GIT_COMMITTER_EMAIL': 'dev@example.com'}
    return subprocess.run(['git', '-C', str(repo), '-c', 'commit.gpgsign=false', '-c', 'init.defaultBranch=main',
                           *args], check=True, capture_output=True, text=True, env=env, **kw).stdout.strip()


@pytest.fixture
def sample_repo(tmp_path):
    """main: one base commit; feature: tagged, untagged, tagged (two IDs), then a merge of main."""
    repo = tmp_path / 'repo'
    repo.mkdir()
    git(repo, 'init', '-q')
    (repo / 'a.txt').write_text('base\n')
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', 'Initial commit')
    git(repo, 'checkout', '-qb', 'feature')
    for i, message in enumerate(['BRK-12: clamp torque', 'Fix whitespace',
                                 'Add test\n\nVerifies SWS_Com_00123 and REQ-7.\n\nRefs: BRK-12']):
        (repo / f'f{i}.txt').write_text(f'{i}\n')
        git(repo, 'add', '.')
        git(repo, 'commit', '-qm', message)
    git(repo, 'checkout', '-q', 'main')
    (repo / 'b.txt').write_text('main\n')
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', 'Main moves on')
    git(repo, 'checkout', '-q', 'feature')
    git(repo, 'merge', '-q', '--no-edit', '--no-ff', 'main')
    return repo


@needs_git
def test_commits_from_git_on_a_sample_repo(sample_repo):
    commits = commits_from_git(sample_repo, 'main..feature')
    assert [c['message'].splitlines()[0] for c in commits] == [
        'BRK-12: clamp torque', 'Fix whitespace', 'Add test', "Merge branch 'main' into feature"]
    assert [len(c['parents']) for c in commits] == [1, 1, 1, 2]
    assert all(c['author'] == 'Dev' and c['authored_at'][:2] == '20' for c in commits)
    head = git(sample_repo, 'rev-parse', 'HEAD')
    pack = minimal()
    pack['change']['head_commit'] = head
    linked, report = link_pack(pack, commits=commits, at=AT)
    assert validate_pack(linked) == []
    # Every commit with an ID links to it; the untagged commit is flagged; the merge is not.
    tagged = {c['sha'] for c in commits if c['message'].startswith(('BRK', 'Add'))}
    linked_commits = {t['target']['ref'] for t in linked['trace_links'] if t['target']['kind'] == 'commit'}
    assert linked_commits == tagged
    [finding] = linked['checks'][-1]['findings']
    assert finding['x-commit'] == commits[1]['sha']
    assert [r['untagged'] for r in report['commits']] == [False, True, False, False]


@needs_git
def test_commits_from_git_refuses_bad_ranges(sample_repo):
    with pytest.raises(ValueError, match='revision range'):
        commits_from_git(sample_repo, '--all')
    with pytest.raises(ValueError, match='revision range'):
        commits_from_git(sample_repo, ' ')
    with pytest.raises(ValueError, match='failed'):
        commits_from_git(sample_repo, 'no-such-branch..feature')
    assert commits_from_git(sample_repo, 'feature..feature') == []


# --- CLI -------------------------------------------------------------------------------------------------------------

@needs_git
def test_cli_report_mode(sample_repo, capsys):
    assert evidence_cli(['link', '--repo-dir', str(sample_repo), '--range', 'main..feature', '--at', AT]) == 0
    out = capsys.readouterr().out
    assert '4 commit(s), 2 cite a requirement ID, 1 untagged' in out and 'REQUIREMENT-IDS: warn' in out
    assert evidence_cli(['link', '--repo-dir', str(sample_repo), '--range', 'main..feature', '--strict']) == 1
    capsys.readouterr()
    assert evidence_cli(['link', '--repo-dir', str(sample_repo), '--range', 'main..feature', '--format', 'json',
                         '--project', 'BRK', '--formats', 'jira']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['requirement_ids'] == ['BRK-12']


@needs_git
def test_cli_fills_a_pack(sample_repo, tmp_path, capsys):
    pr = tmp_path / 'pr.json'
    pr.write_text(json.dumps({'number': 12, 'title': 'Clamp torque', 'body': 'Implements BRK-12', 'state': 'OPEN'}))
    out = tmp_path / 'linked.json'
    code = cli.main(['evidence', 'link', '--pack', str(SAMPLES / 'minimal.json'), '--repo-dir', str(sample_repo),
                     '--range', 'main..feature', '--pr-json', str(pr), '--at', AT, '-o', str(out)])
    assert code == 0
    linked = load_pack(out)
    assert validate_pack(linked) == []
    assert linked['change']['pull_request']['requirement_ids'] == ['BRK-12']
    assert 'REQUIREMENT-IDS: warn' in capsys.readouterr().err
    assert evidence_cli(['validate', str(out)]) == 0


def test_cli_uses_the_commits_a_pack_lists(tmp_path, capsys):
    pack = minimal()
    pack['change']['commits'] = [{'sha': SHA1, 'message': 'REQ-1 done'}]
    src = tmp_path / 'pack.json'
    src.write_text(json.dumps(pack))
    body = tmp_path / 'body.md'
    body.write_text('Satisfies SYS-SSR-42')
    assert evidence_cli(['link', '--pack', str(src), '--pr-number', '3', '--pr-title', 'x',
                         '--pr-body-file', str(body), '--at', AT]) == 0
    linked = json.loads(capsys.readouterr().out)
    assert linked['change']['pull_request']['requirement_ids'] == ['SYS-SSR-42']
    assert linked['checks'][-1]['status'] == 'pass'


def test_cli_with_a_config_file(tmp_path, capsys):
    pack = minimal()
    pack['change']['commits'] = [{'sha': SHA1, 'message': 'DNG-77 and OPS-1'}]
    src = tmp_path / 'pack.json'
    src.write_text(json.dumps(pack))
    config = tmp_path / 'links.json'
    config.write_text(json.dumps({'formats': [], 'patterns': ['DNG-(?P<id>[0-9]+)']}))
    assert evidence_cli(['link', '--pack', str(src), '--config', str(config), '--pattern', 'OPS-[0-9]+',
                         '--at', AT]) == 0
    linked = json.loads(capsys.readouterr().out)
    assert linked['change']['commits'][0]['requirement_ids'] == ['77', 'OPS-1']


@pytest.mark.parametrize('argv, message', [
    (['link'], 'give --range'),
    (['link', '--range', 'x', '--pattern', '('], 'not a valid regex'),
    (['link', '--range', 'x', '--formats', 'nope'], 'unknown format'),
    (['link', '--range', 'x', '--formats', 'none'], 'no requirement ID patterns'),
    (['link', '--range', 'x', '--pr-title', 't'], 'need --pr-number'),
    (['link', '--pack', 'missing.json'], 'cannot read'),
    (['link', '--range', 'x', '--pr-json', 'missing.json'], 'cannot read'),
])
def test_cli_bad_input_exits_2(argv, message, capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert evidence_cli(argv) == 2
    assert message in capsys.readouterr().err


def test_example_config_loads():
    config = load_config(SAMPLES / 'config' / 'requirement-links.json')
    assert find_ids('BRK-12 OPS-1 SWS_Com_00123 DNG-4711 SYS-SSR-4', config) == [
        'BRK-12', 'SWS_Com_00123', '4711', 'SYS-SSR-4']
    pack, _ = link_pack(minimal(), commits=[commit(SHA1, 'BRK-12 and DNG-4711')], config=config, at=AT)
    assert pack['requirements'] == [
        {'id': 'BRK-12', 'source': 'Jira', 'uri': 'https://jira.example.com/browse/BRK-12'},
        {'id': '4711', 'source': 'DOORS Next', 'uri': 'https://doors.example.com/rm/resources/4711'}]
    assert validate_pack(pack) == []


def test_formats_are_documented():
    doc = (ROOT / 'docs' / 'REQUIREMENT_LINKS.md').read_text(encoding='utf-8')
    for name in FORMATS:
        assert f'`{name}`' in doc
    assert 'REQUIREMENT-IDS' in doc
