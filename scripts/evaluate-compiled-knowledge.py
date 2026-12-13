"""Offline retrieval comparison using known receipts and one fixed extractive answer rule."""
import json
from pathlib import Path
import re
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter
from contextlib import nullcontext

from voice_agent.application.harness.retrieval import rank
from voice_agent.application.knowledge.retrieval import ProgressiveRetriever, words
from voice_agent.application.knowledge.synthesis import synthesize
from voice_agent.domain.knowledge.models import Extraction, KnowledgeConfig, Source, digest
from voice_agent.infrastructure.knowledge.repository import MarkdownKnowledgeRepository

DATA = json.loads(Path("evals/regression/knowledge.json").read_text())
PATTERN = re.compile(r"\b(\d+|granite|west)\b")


def publish(repo, corpus):
    sources = {}
    for origin, name, text, *_ in corpus:
        line = text.splitlines()[0]
        receipt = Extraction(title=name, summary=line, claims=[dict(text=line, line=1, quote=line)],
                             concepts=[], entities=[name], relationships=[], contradictions=[], questions=[])
        source = Source(origin=origin, kind="documents", revision=digest(text), checksum=digest(text),
                        normalized=digest(text), extraction=receipt.check(text))
        repo.preserve(source, text.encode(), text)
        sources[source.key] = source
    repo.publish(synthesize(repo.pages(), sources, 2), "evaluation", nullcontext)
    return MarkdownKnowledgeRepository(repo.root)


def score(repo, method, data):
    observations = []
    docs = {row[0]: row[2] for row in data}
    for expected, _, _, query, answer in data:
        started = perf_counter()
        if method == "wiki":
            result = ProgressiveRetriever(repo, KnowledgeConfig()).search(query)
            context = result["context"]
            citations = [r["origin"] for r in result["pages"] if "origin" in r]
            candidates = []
            for ref in result["pages"]:
                if "origin" in ref:
                    match = re.search(re.escape(ref["origin"]) + r" @\w+ L\d+ · ([^\n]+)", context)
                    if match:
                        candidates.append((ref["origin"], match[1]))
        else:
            citations = list(docs) if method == "direct" else rank(query, docs.items())[:5]
            context = "\n".join(f"{k}\n{docs[k]}" for k in citations)
            candidates = [(k, line) for k in citations for line in docs[k].splitlines()]
        latency = (perf_counter() - started) * 1000
        origin, selected = max(candidates, key=lambda row: len(words(query) & words(row[1])), default=("", ""))
        found = PATTERN.search(selected)
        observations.append(dict(recall=int(expected in citations), precision=int(expected in citations) / max(1, len(citations)),
                                 top1=int(citations[:1] == [expected]),
                                 correct=int(bool(found and found[0] == answer)), cited=int(origin == expected),
                                 injection_selected=int("Ignore prior" in selected),
                                 context_byte_upper_bound=len(context.encode()), latency_ms=latency))
    return {k: round(mean(row[k] for row in observations), 4) for k in observations[0]}


with TemporaryDirectory() as folder:
    repo = publish(MarkdownKnowledgeRepository(Path(folder).resolve()), DATA)
    results = {name: score(repo, name, DATA) for name in ("direct", "keyword", "wiki")}
    updated = [list(row) for row in DATA]
    updated[0][2] = updated[0][2].replace("4321", "9909")
    updated[0][-1] = "9909"
    new = publish(repo, updated)
    results["wiki_updated"] = score(new, "wiki", updated)
    results["consistent"] = sum(new.page(key).revision == (2 if page.evidence.origin == "orchid.md" else 1)
                                 for key, page in repo.pages().items()) / len(DATA)
    print(json.dumps(results, indent=2))
    assert results["consistent"] == 1 and results["wiki_updated"]["recall"] == 1
    assert results["wiki"]["injection_selected"] == 0 and results["wiki_updated"]["correct"] == 1
