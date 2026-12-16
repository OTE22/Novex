"""The README's guided build runs examples/first_principles.py; it must keep working against the real harness."""
import runpy
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "first_principles.py"


def test_the_first_principles_walkthrough_runs_and_shows_each_guarantee(monkeypatch, tmp_path, capsys):
    # The example points NOVEX_HOME at a throwaway folder; monkeypatch restores the variable afterwards.
    monkeypatch.setenv("NOVEX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMP", str(tmp_path))
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    runpy.run_path(str(EXAMPLE), run_name="__main__")
    out = capsys.readouterr().out
    assert "tool repo__edit           policy=confirm" in out
    assert "seq  7  answered" in out
    assert "new journal rows: 0" in out
    assert "Command ID reused for a different request." in out
    assert "approve an older revision -> Session changed." in out
    assert "app.py now holds: value = 'new'" in out
    assert "blocked_by: repo__shell(git push*)" in out
