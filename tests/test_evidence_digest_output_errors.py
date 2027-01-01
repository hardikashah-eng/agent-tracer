"""`evidence digest -o` reports an unwritable output path as exit 2, not a traceback (exit 1 = invalid pack)."""
from pathlib import Path

import pytest

from backend import cli
from backend.evidence import pack_digest, load_pack
from backend.evidence.__main__ import main as evidence_cli

MINIMAL = Path(__file__).resolve().parent.parent / 'examples' / 'evidence' / 'minimal.json'


@pytest.mark.parametrize('target', ['missing-dir/sealed.json', '.'])
def test_unwritable_output_is_a_clean_usage_error(capsys, tmp_path, target):
    out = tmp_path / target
    assert evidence_cli(['digest', str(MINIMAL), '-o', str(out)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ''  # no digest printed for a seal that was not written
    assert captured.err.startswith(f'error: cannot write {out}: ')
    assert 'Traceback' not in captured.err


def test_agent_tracer_evidence_route_gives_the_same_exit_code(capsys, tmp_path):
    out = tmp_path / 'nope' / 'sealed.json'
    assert cli.main(['evidence', 'digest', str(MINIMAL), '-o', str(out)]) == 2
    assert 'cannot write' in capsys.readouterr().err


def test_writable_output_still_seals(capsys, tmp_path):
    out = tmp_path / 'sealed.json'
    assert evidence_cli(['digest', str(MINIMAL), '-o', str(out)]) == 0
    digest = capsys.readouterr().out.strip()
    assert digest == pack_digest(load_pack(MINIMAL))
    assert load_pack(out)['integrity']['content_sha256'] == digest
