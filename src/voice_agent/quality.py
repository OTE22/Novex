"""Produce a workspace-local review queue from consented, coarse feedback. Never exports transcripts."""
import argparse
import json
import os
from voice_agent.application.harness.learning_rules import RULES, evaluate
from voice_agent.infrastructure.persistence.storage import connection


def candidates(database):
    """Require five distinct contributors per category. Each owner contributes one vote per signal."""
    sql = """WITH votes AS (
        SELECT s.owner, category, MAX(CASE WHEN rating='bad' THEN 1 ELSE 0 END) AS bad,
               MAX(failed) AS failed, MAX(verified) AS verified
        FROM quality_signals s JOIN quality_consent c ON s.owner=c.owner
        WHERE c.enabled=1 GROUP BY s.owner, category)
        SELECT category, COUNT(*) AS contributors, SUM(bad) AS bad, SUM(failed) AS failed,
               SUM(verified) AS verified FROM votes GROUP BY category
        HAVING COUNT(*) >= 5 ORDER BY SUM(bad) DESC, category"""
    with connection(database) as db:
        rows = [dict(row) for row in db.execute(sql)]
    output = []
    for row in rows:
        category = row["category"]
        if category not in RULES or max(row["bad"], row["failed"]) < 3:
            continue
        _, guidance, positive, negative = RULES[category]
        output.append({**row, "review_required": True, "suggestion": guidance,
                       "regression": {"positive": positive, "negative": negative,
                                      "selection_checks": evaluate(category, "")}})
    return {"format": 1, "candidates": output}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", help="Path to a local Novex database. Otherwise use VOICE_AGENT_DATABASE_URL.")
    args = parser.parse_args()
    print(json.dumps(candidates(args.sqlite or os.environ["VOICE_AGENT_DATABASE_URL"]), indent=2))


if __name__ == "__main__":
    main()
