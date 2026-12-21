"""Doc commands run in CI: the marker parser, the runner, and the ISO 26262 / HIL walkthrough end to end (TRC-22)."""
import hashlib
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import doc_check  # noqa: E402

WALKTHROUGH = ROOT / 'docs' / 'SAFETY_HIL_WALKTHROUGH.md'
needs_bash = pytest.mark.skipif(shutil.which('bash') is None, reason='bash is not installed')
needs_git = pytest.mark.skipif(shutil.which('git') is None, reason='git is not installed')

DOC = '''# Demo

```bash
echo "unmarked blocks are documentation only"
```

<!-- doc-check -->
```bash
echo hello > note.txt
```

<!-- doc-check: exit=3 expect="hello" expect='two words' -->
```sh
cat note.txt
echo two words
exit 3
```

    <!-- doc-check -->
    ```bash
    echo indented
    ```
'''


def test_parse_blocks_reads_markers_and_options():
    blocks = doc_check.parse_blocks(DOC)
    assert [b.line for b in blocks] == [8, 13, 20]
    assert blocks[0].script == 'echo hello > note.txt\n' and blocks[0].exit == 0 and blocks[0].expect == []
    assert blocks[1].exit == 3 and blocks[1].expect == ['hello', 'two words']
    assert blocks[1].script == 'cat note.txt\necho two words\nexit 3\n'
    assert blocks[2].script == 'echo indented\n'


@pytest.mark.parametrize('doc, message', [
    ('<!-- doc-check -->\n\n```bash\necho\n```\n', 'directly above'),
    ('<!-- doc-check -->\n```python\nprint(1)\n```\n', 'bash or sh blocks only'),
    ('<!-- doc-check -->\n```\necho\n```\n', 'untagged'),
    ('<!-- doc-check: retries=2 -->\n```bash\necho\n```\n', 'unknown doc-check option'),
    ('<!-- doc-check: exit=one -->\n```bash\necho\n```\n', 'unknown doc-check option'),
    ('<!-- doc-check: expect="open -->\n```bash\necho\n```\n', 'cannot read'),
    ('<!-- doc-check -->\n```bash\necho\n', 'never closed'),
])
def test_parse_blocks_rejects_malformed_markers(doc, message):
    with pytest.raises(doc_check.DocError, match=message):
        doc_check.parse_blocks(doc)


def test_broken_links_ignores_web_links_anchors_and_code(tmp_path):
    (tmp_path / 'there.md').write_text('x')
    doc = ('[ok](there.md) [anchor](there.md#part) [web](https://example.com/x) [mail](mailto:a@b)\n'
           '[local](#section) [gone](missing.md#x)\n```bash\necho "[not a link](nope.md)"\n```\n')
    assert doc_check.broken_links(doc, tmp_path) == ['missing.md#x']


@needs_bash
def test_run_blocks_shares_files_checks_exit_and_output(tmp_path):
    results = doc_check.run_blocks(doc_check.parse_blocks(DOC), tmp_path)
    assert [r['ok'] for r in results] == [True, True, True]
    assert results[1]['exit'] == 3 and 'two words' in results[1]['output']
    assert (tmp_path / 'note.txt').read_text() == 'hello\n'


@needs_bash
def test_run_blocks_reports_wrong_exit_missing_text_and_failed_middle_command(tmp_path):
    doc = ('<!-- doc-check: expect="never printed" -->\n```bash\necho something\n```\n'
           '<!-- doc-check -->\n```bash\nfalse\necho "not reached"\n```\n'
           '<!-- doc-check -->\n```bash\nfalse | cat\n```\n')
    first, second, third = doc_check.run_blocks(doc_check.parse_blocks(doc), tmp_path)
    assert not first['ok'] and first['exit'] == 0 and first['missing'] == ['never printed']
    assert not second['ok'] and second['exit'] == 1 and 'not reached' not in second['output']
    assert not third['ok'] and third['exit'] == 1   # pipefail


@needs_bash
def test_run_blocks_environment_is_pinned(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_TRACER_SAFETY_MANIFEST', '/nowhere.json')
    monkeypatch.setenv('AGENT_HIL_PROJECT', '/nowhere')
    doc = ('<!-- doc-check: expect="manifest=[]" expect="interp-ok" expect="backend-ok" -->\n```bash\n'
           'echo "manifest=[${AGENT_TRACER_SAFETY_MANIFEST:-}${AGENT_HIL_PROJECT:-}]"\n'
           'python -c "import sys; assert sys.executable; print(\'interp-ok\')"\n'
           'python3 -c "import backend; print(\'backend-ok\')"\n```\n')
    (result,) = doc_check.run_blocks(doc_check.parse_blocks(doc), tmp_path)
    assert result['ok'], result['output']


@needs_bash
def test_run_blocks_times_out(tmp_path):
    doc = '<!-- doc-check -->\n```bash\nsleep 5\n```\n'
    (result,) = doc_check.run_blocks(doc_check.parse_blocks(doc), tmp_path, timeout=0.5)
    assert result['exit'] is None and not result['ok'] and 'timed out' in result['output']


@needs_bash
def test_cli_exit_codes(tmp_path, capsys):
    good = tmp_path / 'good.md'
    good.write_text('<!-- doc-check -->\n```bash\necho fine\n```\n')
    bad = tmp_path / 'bad.md'
    bad.write_text('<!-- doc-check: exit=1 -->\n```bash\necho fine\n```\n[gone](missing.md)\n')
    malformed = tmp_path / 'malformed.md'
    malformed.write_text('<!-- doc-check -->\ntext\n')
    assert doc_check.main([str(good)]) == 0
    assert doc_check.main([str(bad), '--workdir', str(tmp_path / 'work')]) == 1
    out = capsys.readouterr().out
    assert 'broken link missing.md' in out and 'exit 0, expected 1' in out
    assert doc_check.main([str(malformed)]) == 2
    assert doc_check.main([str(good), '--list']) == 0
    assert 'exit=0' in capsys.readouterr().out


def _digests(paths):
    return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


@needs_bash
@needs_git
def test_safety_and_hil_walkthrough_runs_as_written(tmp_path):
    """TRC-22: every marked command in the walkthrough runs and prints what the doc says, without touching the checkout."""
    text = WALKTHROUGH.read_text(encoding='utf-8')
    assert doc_check.broken_links(text, WALKTHROUGH.parent) == []
    blocks = doc_check.parse_blocks(text)
    assert len(blocks) >= 20
    assert {b.exit for b in blocks} == {0, 1, 2}   # pass, gate failure and refused edit/push are all shown
    tracked = sorted((ROOT / 'docs' / 'samples').glob('*.md')) + sorted((ROOT / 'examples' / 'safety').glob('*.json')) \
        + sorted((ROOT / 'examples' / 'perf').glob('*.json'))
    before = _digests(tracked)
    results = doc_check.run_blocks(blocks, tmp_path)
    failures = [f"line {r['line']}: exit {r['exit']} (expected {r['expected_exit']}), missing {r['missing']}\n{r['output']}"
                for r in results if not r['ok']]
    assert not failures, '\n\n'.join(failures)
    assert _digests(tracked) == before
    assert (tmp_path / 'safety-demo' / 'iso26262-report.md').exists()
    assert (tmp_path / 'perf-demo' / 'perf-report.md').exists()


def test_demo_out_option_matches_the_committed_samples(tmp_path):
    """--out writes the same report the repository's sample holds, so the walkthrough and docs/samples agree."""
    from examples import perf_demo, safety_demo
    safety_demo.main(['--out', str(tmp_path / 'safety')])
    perf_demo.main(['--out', str(tmp_path / 'perf')])
    samples = ROOT / 'docs' / 'samples'
    assert (tmp_path / 'safety' / 'iso26262-report.md').read_text() == (samples / 'iso26262-report.md').read_text()
    assert (tmp_path / 'perf' / 'perf-report.md').read_text() == (samples / 'perf-report.md').read_text()
    assert (tmp_path / 'safety' / 'requirements.json').read_text() == \
        (ROOT / 'examples' / 'safety' / 'requirements.json').read_text()
    assert len(list((tmp_path / 'safety' / 'sessions').glob('*.json'))) == 6
    assert len(list((tmp_path / 'perf' / 'sessions').glob('*.json'))) == 5
