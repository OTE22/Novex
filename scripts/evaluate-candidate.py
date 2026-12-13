"""Compare a candidate agent profile with the baseline profile on one dataset. Reject any regression.

A candidate is a reviewed prompt, skill, guidance or routing change expressed as an agent profile. Both runs use
the ordinary evaluation runner in its own disposable store, so the gate measures the shared harness, not a copy.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def run(dataset, config, output):
    command = [sys.executable, "-m", "voice_agent.evaluation", str(dataset), "--output", str(output)]
    if config:
        command += ["--config", str(config)]
    finished = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
    if not Path(output).exists():
        raise RuntimeError(f"Evaluation did not produce a report: {finished.stderr.strip()[-800:]}")
    return json.loads(Path(output).read_text(encoding="utf-8"))


def compare(baseline, candidate, critical=()):
    """Per-case deltas. Any regression rejects the candidate; critical cases are listed separately."""
    before = {case["case"]: case["passed"] for case in baseline["cases"]}
    after = {case["case"]: case["passed"] for case in candidate["cases"]}
    if before.keys() != after.keys() or baseline["dataset_sha256"] != candidate["dataset_sha256"]:
        raise ValueError("Both runs must evaluate the same dataset.")
    regressions = sorted(c for c in before if before[c] and not after[c])
    return {"dataset_sha256": baseline["dataset_sha256"], "cases": len(before),
            "baseline_passed": sum(before.values()), "candidate_passed": sum(after.values()),
            "regressions": regressions, "critical_regressions": [c for c in regressions if c in set(critical)],
            "improvements": sorted(c for c in before if after[c] and not before[c]),
            "accepted": not regressions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--candidate-config", type=Path, required=True)
    parser.add_argument("--baseline-config", type=Path)
    parser.add_argument("--critical", nargs="*", default=[],
                        help="Case IDs for permission, duplicate-effect or unauthorized-action checks.")
    args = parser.parse_args()
    with TemporaryDirectory() as root:
        baseline = run(args.dataset, args.baseline_config, Path(root) / "baseline.json")
        candidate = run(args.dataset, args.candidate_config, Path(root) / "candidate.json")
    report = compare(baseline, candidate, args.critical)
    print(json.dumps(report, indent=2))
    return 0 if report["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
