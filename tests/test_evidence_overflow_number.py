"""A number too large for a double (1e999) is refused like NaN and Infinity, not read as inf."""
import json
from pathlib import Path

import pytest

from backend.evidence import PackError, parse_pack, validate_pack, with_digest
from backend.evidence.__main__ import main

MINIMAL = Path(__file__).resolve().parent.parent / 'examples' / 'evidence' / 'minimal.json'


def _with_extension(number: str) -> str:
    """The minimal sample pack plus an ``x-`` extension field written as ``number``."""
    return json.dumps(json.loads(MINIMAL.read_text(encoding='utf-8')))[:-1] + f', "x-latency_ms": {number}}}'


@pytest.mark.parametrize('number', ['1e999', '-1e999', '1E400', '2.5e+308'])
def test_out_of_range_number_is_refused(number):
    with pytest.raises(PackError, match='out of range'):
        parse_pack(_with_extension(number))


@pytest.mark.parametrize('number, value', [('1e308', 1e308), ('1e-999', 0.0), ('-0.5', -0.5), ('12', 12)])
def test_finite_numbers_still_parse(number, value):
    pack = parse_pack(_with_extension(number))
    assert pack['x-latency_ms'] == value
    assert validate_pack(pack) == []
    assert with_digest(pack)['integrity']['content_sha256']


def test_cli_does_not_call_an_unsealable_pack_valid(tmp_path, capsys):
    path = tmp_path / 'pack.json'
    path.write_text(_with_extension('1e999'), encoding='utf-8')
    assert main(['validate', str(path)]) == 2
    assert 'out of range' in capsys.readouterr().out
    assert main(['digest', str(path)]) == 2
