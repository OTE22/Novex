"""Traverse indexes before pages, and only open raw evidence for selected claims."""
from collections import deque
import re
from time import monotonic

from voice_agent.application.ports.knowledge import KnowledgeRepository


def words(text):
    return set(re.findall(r"\w{2,}", text.casefold())) - set(
        "that this what where which with does are was how who the and for from our about please tell wiki knowledge".split())


class ProgressiveRetriever:
    """Select two relevant indexes, bound graph expansion, and return auditable evidence."""

    def __init__(self, repo: KnowledgeRepository, config):
        self.repo, self.config = repo, config

    def search(self, query, *, key=None, cap=None):
        start = monotonic()
        cfg = self.config
        limit = min(cfg.tokens, cap if cap is not None else cfg.tokens)
        terms = words(query)
        roots = self.repo.index()
        categories = sorted(((len(terms.intersection(r["keywords"])), r["id"]) for r in roots),
                            key=lambda pair: (-pair[0], pair[1]))
        seen, hits, indexes, context, refs = set(), [], [], "", []
        for score, category in categories:
            if key or not score or len(indexes) == 2 or monotonic() - start >= cfg.seconds:
                break
            indexes.append(category)
            for row in self.repo.index(category):
                if row["status"] in {"pointer", "gap"}:
                    continue
                match = len(terms & words(row["title"] + " " + " ".join(row["aliases"]))) * 4
                match += len(terms & words(row["description"]))
                if match:
                    hits.append((-match, row["id"]))
        # Avoid filling the context with incidental one-word matches when a title matches strongly.
        best = max((-score for score, _ in hits), default=0)
        queue = deque([(key, 0)] if key else [(k, 0) for score, k in sorted(hits) if -score * 2 >= best])
        # UTF-8 bytes bound byte-fallback tokenizers conservatively, even for code and non-Latin text.
        while queue and len(refs) < cfg.pages and monotonic() - start < cfg.seconds:
            item, depth = queue.popleft()
            if item in seen or depth > cfg.depth:
                continue
            seen.add(item)
            page = self.repo.page(item)
            remaining = limit - len(context.encode())
            if remaining < 100:
                break
            header = f"\n[[{item}]] r{page.revision} ({page.status})\n"
            evidence = ""
            if monotonic() - start >= cfg.seconds:
                break
            if page.evidence:
                source = page.evidence
                claim = max(source.extraction.claims, key=lambda c: len(words(c.text) & terms))
                excerpt = self.repo.excerpt(item, claim.line)
                evidence = f"{source.origin} @{source.checksum[:12]} L{claim.line} · {excerpt}\n"
            # Direct reads retain the full Markdown. In a search, avoid repeating the source
            # line as title, summary, attributed claim and original excerpt.
            body = page.body
            if page.evidence and not key:
                e = page.evidence.extraction
                body = "\n".join(([] if e.summary == excerpt else [e.summary]) +
                                 ["Conflicting evidence · " + c for c in e.contradictions])
            fragment = header + evidence + body + "\n"
            budget = remaining if key and not refs else min(remaining, max(400, limit // 2))
            if len(header.encode()) > budget or monotonic() - start >= cfg.seconds:
                break
            context += fragment.encode()[:budget].decode(errors="ignore")
            refs.append(dict(id=item, revision=page.revision, depth=depth, sources=page.sources,
                             **({"origin": source.origin, "checksum": source.checksum, "line": claim.line}
                                if page.evidence else {})))
            if depth < cfg.depth:
                queue.extendleft((k, depth + 1) for k in reversed(page.sources + page.related) if k not in seen)
        used = len(context.encode())
        return dict(generation=self.repo.generation, indexes=indexes, pages=refs, context=context,
                    metrics=dict(elapsed_ms=round((monotonic() - start) * 1000), pages=len(refs),
                                 token_upper_bound=used, budget=limit, utilization=used / max(limit, 1),
                                 citation_coverage=sum("origin" in r or bool(r["sources"]) for r in refs)
                                 / max(len(refs), 1)))
