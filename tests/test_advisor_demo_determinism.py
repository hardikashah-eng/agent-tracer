"""The advisor demo regenerates tracked files; a rerun must not change them.

examples/advisor/ledger.json is committed. The demo stamped its entry with the
wall-clock ``recorded_at`` from ``make_entry``, so every run left the checkout
dirty even though the docs call the demo's data synthetic and deterministic.
"""
import json

import examples.advisor_demo as demo


def _run(monkeypatch, root):
    monkeypatch.setattr(demo, 'ROOT', root)
    monkeypatch.setattr(demo, 'OUT', root / 'examples' / 'advisor')
    demo.main()
    return root / 'examples' / 'advisor' / 'ledger.json'


def test_demo_ledger_is_byte_identical_across_runs(tmp_path, monkeypatch, capsys):
    first = _run(monkeypatch, tmp_path / 'a').read_bytes()
    second = _run(monkeypatch, tmp_path / 'b').read_bytes()
    capsys.readouterr()
    assert first == second


def test_demo_ledger_recorded_at_is_on_the_synthetic_timeline(tmp_path, monkeypatch, capsys):
    ledger = json.loads(_run(monkeypatch, tmp_path).read_text(encoding='utf-8'))
    capsys.readouterr()
    [entry] = ledger
    # Recorded when the retry guard was applied, not when the demo happened to run.
    assert entry['recorded_at'] == entry['applied_at'] == demo.BASE_TS + 6.5 * 3600


def test_demo_writes_only_under_its_root(tmp_path, monkeypatch, capsys):
    _run(monkeypatch, tmp_path)
    capsys.readouterr()
    written = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob('*') if p.is_file()}
    assert 'examples/advisor/ledger.json' in written
    assert 'docs/samples/advisor-report.html' in written
