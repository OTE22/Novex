"""Train and evaluate a small lexical task classifier. No network, session store or model API."""
from collections import Counter
from hashlib import sha256
import json
from math import log
from pathlib import Path
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


Task = Literal["coding", "explanation", "translation"]


class RouteScore(BaseModel):
    """Hold operator-reviewed outcome counts and measured costs for one model and task."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    task: Task
    selector: str = Field(min_length=1)
    passed: int = Field(ge=0)
    trials: int = Field(ge=5)
    p95_ms: int = Field(gt=0)
    usd: float = Field(ge=0)


class RoutingPolicy(BaseModel):
    """Pin an approved classifier and its rollout, eligibility and task-specific ranking policy."""
    model_config = ConfigDict(extra="forbid", strict=True)
    artifact: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    scores: list[RouteScore] = Field(min_length=1)
    mode: Literal["quality", "economy", "balanced"] = "quality"
    local_only: bool = False
    percent: int = Field(default=0, ge=0, le=100)


def words(text):
    return re.findall(r"[^\W_]+", text[:4000].casefold())


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def classify(model, text):
    """Use multinomial naive Bayes with uniform priors. Abstain on ties or unknown wording."""
    counts = model["counts"]
    vocab = set().union(*(c.keys() for c in counts.values()))
    features = set(words(text)) & vocab
    if not features:
        return None
    scores = {}
    for label, counts_for_class in counts.items():
        denominator = sum(counts_for_class.values()) + len(vocab)
        scores[label] = sum(log((counts_for_class.get(w, 0) + 1) / denominator) for w in sorted(features))
    first, second, *_ = sorted(scores, key=scores.get, reverse=True)
    return first if scores[first] - scores[second] >= log(1.45) else None


def train(dataset):
    """Fit only the training split and reject normalized duplicates, missing labels and weak results."""
    labels = {"coding", "explanation", "translation"}
    if dataset.get("source") != "novex-synthetic-v1" or set(dataset) != {"source", "train", "holdout"}:
        raise ValueError("Expected the synthetic routing corpus.")
    seen = set()
    for split in ("train", "holdout"):
        if set(dataset[split]) != labels:
            raise ValueError("Missing task category.")
        for examples in dataset[split].values():
            if not isinstance(examples, list) or len(examples) < 3:
                raise ValueError("Insufficient examples.")
            for text in examples:
                key = tuple(words(text))
                if not key or key in seen:
                    raise ValueError("Empty or duplicate routing example.")
                seen.add(key)
    model = {"format": 1, "dataset": digest(dataset),
             "counts": {task: dict(Counter(word for example in examples for word in words(example)))
                        for task, examples in dataset["train"].items()}}
    model["holdout"] = {task: {"passed": sum(classify(model, t) == task for t in examples),
                               "total": len(examples)} for task, examples in dataset["holdout"].items()}
    if not passes(model):
        raise ValueError("Classifier failed the per-task holdout threshold.")
    return model


def passes(model):
    return (model["format"] == 1 and set(model["counts"]) == set(model["holdout"]) ==
            {"coding", "translation", "explanation"} and all(
                row["total"] >= 3 and 0.8 * row["total"] <= row["passed"] <= row["total"]
                for row in model["holdout"].values()))


class ModelRouter:
    """Rank only configured models using approved measurements and a stable session cohort."""

    def __init__(self, policy, directory, providers):
        from voice_agent.config import loopback_endpoint
        self.policy = policy
        names = [provider.selector for provider in providers]
        if len(set(names)) != len(names) or not names:
            raise ValueError("Routing needs distinct configured models.")
        if policy.local_only and any(not loopback_endpoint(p.config.url) for p in providers):
            raise ValueError("Local-only routing requires loopback for every model including fallbacks.")
        pairs = set()
        for row in policy.scores:
            pair = (row.task, row.selector)
            if row.selector not in names or row.passed > row.trials or pair in pairs:
                raise ValueError("Invalid, unconfigured or duplicate routing score.")
            pairs.add(pair)
        contents = (Path(directory) / policy.artifact).read_bytes()
        if sha256(contents).hexdigest() != policy.sha256:
            raise ValueError("Routing classifier digest mismatch.")
        self.model = json.loads(contents)
        if not passes(self.model):
            raise ValueError("Unqualified routing classifier.")

    def order(self, providers, sid, messages, *, mode=None, force=False):
        """Rank the eligible providers. Only providers passed in are returned, so callers' limits hold."""
        cohort = int(sha256(sid.encode()).hexdigest()[:8], 16) % 100
        if not force and cohort >= self.policy.percent:
            return providers, "baseline"
        request = next((m.get("content") for m in reversed(messages) if m.get("role") == "user"), "")
        task = classify(self.model, request) if isinstance(request, str) else None
        ranked = []
        for row in self.policy.scores:
            if row.task != task:
                continue
            # Smooth results from small samples. Economy still requires 80% verified completion.
            quality = (row.passed + 1) / (row.trials + 2)
            if row.passed < .8 * row.trials:
                continue
            rank = {"quality": (-quality, row.p95_ms, row.usd),
                    "economy": (row.usd, -quality, row.p95_ms),
                    "balanced": (-quality, row.usd, row.p95_ms)}[mode or self.policy.mode]
            ranked.append((rank, row.selector))
        if not ranked:
            return providers, "baseline"
        priority = {name: i for i, (_, name) in enumerate(sorted(ranked))}
        return tuple(sorted(providers, key=lambda p: priority.get(p.selector, len(providers)))), task
