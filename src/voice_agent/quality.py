"""Produce a workspace-local review queue from consented, coarse feedback. Never exports transcripts."""
import argparse
import json
import os
from pathlib import Path
from voice_agent.application.harness.learning_rules import RULES, evaluate, fingerprint
from voice_agent.infrastructure.persistence.storage import connection

# Fewer contributors than this could identify a person, so their signals are never reported.
MIN_CONTRIBUTORS = 5
# Distinct contributors reporting the same problem before it becomes a candidate.
MIN_EVIDENCE = 3


def candidates(database):
    """Require five distinct contributors per category. Each owner contributes one vote per signal."""
    sql = """WITH votes AS (
        SELECT s.owner, category, MAX(CASE WHEN rating='bad' THEN 1 ELSE 0 END) AS bad,
               MAX(failed) AS failed, MAX(verified) AS verified,
               MAX(COALESCE(o.failed_last, 0)) AS failed_last,
               MAX(CASE WHEN COALESCE(o.unverified, 0) > 0 THEN 1 ELSE 0 END) AS unverified,
               MAX(CASE WHEN COALESCE(o.declined, 0) > 0 THEN 1 ELSE 0 END) AS declined
        FROM quality_signals s JOIN quality_consent c ON s.owner=c.owner
        LEFT JOIN quality_outcomes o ON o.session=s.session AND o.seq=s.seq
        WHERE c.enabled=1 GROUP BY s.owner, category)
        SELECT category, COUNT(*) AS contributors, SUM(bad) AS bad, SUM(failed) AS failed,
               SUM(verified) AS verified, SUM(failed_last) AS failed_last, SUM(unverified) AS unverified,
               SUM(declined) AS declined
        FROM votes GROUP BY category
        HAVING COUNT(*) >= ? ORDER BY SUM(bad) DESC, category"""
    with connection(database) as db:
        rows = [dict(row) for row in db.execute(sql, (MIN_CONTRIBUTORS,))]
    output = []
    for row in rows:
        category = row["category"]
        # A rating alone can be wrong; objective outcomes count as evidence independently of it.
        if category not in RULES or max(row["bad"], row["failed"], row["failed_last"], row["unverified"]) < MIN_EVIDENCE:
            continue
        _, guidance, positive, negative = RULES[category]
        output.append({**row, "review_required": True, "suggestion": guidance,
                       "regression": {"positive": positive, "negative": negative,
                                      "selection_checks": evaluate(category, "")}})
    return {"format": 1, "candidates": output}


def regression_case(candidate):
    """A reproducible guidance-selection case. It holds catalogue text and counts, never user content."""
    category = candidate["category"]
    rule = fingerprint(category)
    return {"id": f"guidance-{category}-{rule[:12]}", "category": category, "rule_sha256": rule,
            "positive": candidate["regression"]["positive"], "negative": candidate["regression"]["negative"],
            "evidence": {k: candidate[k] for k in ("contributors", "bad", "failed", "failed_last", "unverified")}}


def emit(report, folder):
    """Write one review file per candidate. A reviewer promotes accepted files into the regression suite."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for candidate in report["candidates"]:
        case = regression_case(candidate)
        path = folder / f"{case['id']}.json"
        path.write_text(json.dumps(case, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        written.append(path)
    return written


SUITE = Path(__file__).resolve().parents[2] / "evals" / "regression" / "guidance.json"
CASE_FIELDS = {"id", "category", "rule_sha256", "positive", "negative", "evidence"}


def check_case(case):
    """Reject a case whose rule changed after review, or whose examples no longer select correctly."""
    if not isinstance(case, dict) or set(case) != CASE_FIELDS or case.get("category") not in RULES:
        raise ValueError("Not a guidance regression case.")
    if case["rule_sha256"] != fingerprint(case["category"]):
        raise ValueError(f"{case['id']}: the rule changed after review. Review the case again.")
    _, _, positive, negative = RULES[case["category"]]
    if (case["positive"], case["negative"]) != (positive, negative):
        raise ValueError(f"{case['id']}: examples differ from the reviewed catalogue.")
    failed = [name for name, ok in evaluate(case["category"], "").items() if not ok]
    if failed:
        raise ValueError(f"{case['id']}: selection checks failed: {', '.join(failed)}.")


def promote(candidate_path, suite=SUITE):
    """Add one reviewed candidate to the CI suite. Returns False when it is already there."""
    case = json.loads(Path(candidate_path).read_text(encoding="utf-8"))
    check_case(case)
    suite = Path(suite)
    cases = json.loads(suite.read_text(encoding="utf-8")) if suite.exists() else []
    if any(existing["id"] == case["id"] for existing in cases):
        return False
    cases = sorted([*cases, case], key=lambda item: item["id"])
    pending = suite.with_suffix(".tmp")
    pending.write_text(json.dumps(cases, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(pending, suite)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", help="Path to a local Novex database. Otherwise use VOICE_AGENT_DATABASE_URL.")
    parser.add_argument("--emit", type=Path, help="Folder for regression candidates awaiting review.")
    args = parser.parse_args()
    report = candidates(args.sqlite or os.environ["VOICE_AGENT_DATABASE_URL"])
    if args.emit:
        report["emitted"] = [str(path) for path in emit(report, args.emit)]
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
