"""The candidate gate runs the real evaluator twice and rejects any regression."""
import json
from pathlib import Path
import runpy

ROOT = Path(__file__).resolve().parents[2]
gate = runpy.run_path(str(ROOT / "scripts/evaluate-candidate.py"))


def test_identical_candidate_is_accepted_and_a_regressing_one_rejected(tmp_path):
    dataset = ROOT / "evals/regression/offline.json"
    same = tmp_path / "same.json"
    same.write_text("{}", encoding="utf-8")
    baseline = gate["run"](dataset, None, tmp_path / "baseline.json")
    unchanged = gate["compare"](baseline, gate["run"](dataset, same, tmp_path / "same-report.json"))
    assert unchanged["accepted"] and unchanged["regressions"] == []
    # Pointing the profile at a model that is not running changes the no-provider outcome.
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"model": {"url": "http://127.0.0.1:9/v1/chat/completions", "model": "absent"}}),
                      encoding="utf-8")
    regressed = gate["compare"](baseline, gate["run"](dataset, broken, tmp_path / "broken-report.json"),
                                critical=["no-provider"])
    assert not regressed["accepted"]
    assert regressed["regressions"] == regressed["critical_regressions"] == ["no-provider"]


def test_reports_for_different_datasets_are_refused():
    import pytest
    a = {"dataset_sha256": "a", "cases": [{"case": "x", "passed": True}]}
    with pytest.raises(ValueError):
        gate["compare"](a, {**a, "dataset_sha256": "b"})
