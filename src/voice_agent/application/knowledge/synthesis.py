"""A single deterministic writer merges original evidence after the extraction barrier."""
from collections import defaultdict

from voice_agent.domain.knowledge.models import Page, digest, slug, timestamp


def revise(old, page):
    if not old:
        return page
    fields = {"created", "updated", "revision"}
    if old.model_dump(exclude=fields) == page.model_dump(exclude=fields):
        return old
    return page.model_copy(update=dict(created=old.created, updated=timestamp(), revision=old.revision + 1))


def promote(sources, threshold):
    """One vote per origin and normalized text. Notes and model answers never vote."""
    groups = defaultdict(dict)
    aliases = defaultdict(set)
    for source in sorted(sources.values(), key=lambda s: s.origin):
        for category in ("concepts", "entities"):
            for name in getattr(source.extraction, category):
                key = category + "/" + slug(name)
                aliases[key].add(name)
                groups[key][source.page_id] = source
    return {k: (sorted(aliases[k]), group) for k, group in groups.items()
            if len({s.normalized for s in group.values()}) >= threshold}


def attributed(source):
    e = source.extraction
    ref = "[[" + source.page_id + "]]"
    return [f"- {c.text} {ref} L{c.line}" for c in e.claims] + [
        f"- **Conflicting evidence** {item} {ref}" for item in e.contradictions
    ] + [f"- Relationship · {item} {ref}" for item in e.relationships]


def synthesize(previous, sources, threshold):
    # Regenerate source-specific questions from the live receipts. Retire gaps that
    # disappeared with a source and never count a reviewed answer as new evidence.
    pages = {k: v for k, v in previous.items() if v.type == "notes" or
             (v.type == "questions" and (not v.sources or v.status == "resolved"))}
    topics = promote(sources, threshold)
    for source in sorted(sources.values(), key=lambda s: s.page_id):
        e, key = source.extraction, source.page_id
        prior = previous.get(key)
        if prior and prior.evidence and prior.evidence.model_dump(exclude={"acquired"}) == source.model_dump(exclude={"acquired"}):
            source = prior.evidence
        links = sorted(k for k, (_, members) in topics.items() if key in members)
        body = "\n".join([f"# {e.title}", e.summary, f"Origin · {source.origin} @ {source.revision}",
                          "Concepts · " + ", ".join(e.concepts), "Entities · " + ", ".join(e.entities),
                          *attributed(source), *("Open · " + q for q in e.questions),
                          " ".join("[[" + k + "]]" for k in links)])
        pages[key] = Page(id=key, type=key.split("/")[0], title=e.title, description=e.summary,
                          status="derived", evidence=source, related=links, body=body)
        for question in e.questions:
            qid = "questions/" + digest(key + question)[:20]
            pages.setdefault(qid, Page(id=qid, title=question[:100].replace("[", "(").replace("]", ")")
                                       .replace("<", "(").replace(">", ")").replace("\n", " "),
                                       type="questions", status="gap", description=question, sources=[key],
                                       body=f"{question}\n[[{key}]]"))
    for key, (names, members) in sorted(topics.items()):
        title = names[0]
        related = sorted({link for k in members for link in pages[k].related} - {key})
        description = f"{title} · {len(members)} sources. " + " ".join(
            source.extraction.summary[:160] for source in members.values())
        body = "\n".join([f"# {title}", "Derived synthesis · review disagreements against the originals.",
                          *dict.fromkeys(line for source in members.values() for line in attributed(source)),
                          " ".join("[[" + k + "]]" for k in related)])
        pages[key] = Page(id=key, type=key.split("/")[0], title=title, aliases=names[1:],
                          description=description[:800], sources=sorted(members), related=related,
                          status="derived", body=body)
    for key, page in pages.items():
        if page.type in {"questions", "notes"}:
            page = page.model_copy(update={field: [k for k in getattr(page, field) if k in pages]
                                           for field in ("sources", "related")})
        pages[key] = revise(previous.get(key), page)
    return pages
