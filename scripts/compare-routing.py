"""Compare automatic routing with each fixed model on the held-out routing prompts, offline.

Expected completion, cost and latency come from the policy's reviewed per-task measurements. This compares
policies; it does not measure live model quality. Collect new measurements before trusting a change.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from voice_agent.application.routing import RoutingPolicy, classify

DATA = Path(__file__).resolve().parents[1] / "evals" / "routing"


def compare(policy, classifier, holdout):
    scores = {(row.task, row.selector): row for row in policy.scores}
    models = sorted({row.selector for row in policy.scores})

    def best(task, mode):
        rows = [r for r in policy.scores if r.task == task and r.passed >= .8 * r.trials]
        rank = {"quality": lambda r: (-(r.passed + 1) / (r.trials + 2), r.p95_ms, r.usd),
                "economy": lambda r: (r.usd, -(r.passed + 1) / (r.trials + 2), r.p95_ms),
                "balanced": lambda r: (-(r.passed + 1) / (r.trials + 2), r.usd, r.p95_ms)}[mode]
        return min(rows, key=rank).selector if rows else None

    prompts = [(task, text) for task, texts in holdout.items() for text in texts]
    report = {"prompts": len(prompts), "strategies": {}}
    strategies = {f"fixed:{m}": (lambda task, m=m: m) for m in models}
    strategies.update({f"auto:{mode}": (lambda task, mode=mode: best(task, mode))
                       for mode in ("quality", "balanced", "economy")})
    for name, choose in strategies.items():
        rows = []
        for _, text in prompts:
            task = classify(classifier, text)
            chosen = choose(task) if task else None
            # An abstention or an unmeasured pair falls back to the first configured model.
            row = scores.get((task, chosen)) or scores.get((task, models[0]))
            if row:
                rows.append(row)
        if rows:
            report["strategies"][name] = {
                "measured_prompts": len(rows),
                "expected_completion": round(sum(r.passed / r.trials for r in rows) / len(rows), 3),
                "mean_usd": round(sum(r.usd for r in rows) / len(rows), 5),
                "worst_p95_ms": max(r.p95_ms for r in rows)}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path, help="An agent profile with a routing section, or the routing section.")
    parser.add_argument("--data", type=Path, default=DATA)
    args = parser.parse_args()
    raw = json.loads(args.policy.read_text(encoding="utf-8"))
    policy = RoutingPolicy.model_validate(raw.get("routing", raw))
    artifact = (args.data / policy.artifact).read_bytes()
    if sha256(artifact).hexdigest() != policy.sha256:
        parser.error("Routing classifier digest mismatch.")
    holdout = json.loads((args.data / "synthetic.json").read_text(encoding="utf-8"))["holdout"]
    print(json.dumps(compare(policy, json.loads(artifact), holdout), indent=2))


if __name__ == "__main__":
    main()
