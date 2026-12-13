"""Rank allowed knowledge, explain prompt selection and route explicit operator queries."""
import json
from time import perf_counter

from voice_agent.application.ports import Tool


INSPECT = Tool("knowledge__inspect", "Inspect authorized knowledge for this session.",
               {"type": "object", "properties": {
                   "action": {"enum": ["status", "rebuild", "search", "explain"]},
                   "query": {"type": "string", "maxLength": 300}},
                "required": ["action"], "additionalProperties": False},
               "read", "novex-knowledge-v1", "harness")


def knowledge_request(text):
    command, _, rest = text.strip().partition(" ")
    if command != "/knowledge":
        return text
    action, _, query = rest.strip().partition(" ")
    action = action or "status"
    query = query.strip()
    if action not in ("status", "rebuild", "search", "explain"):
        from voice_agent.application.knowledge.manager import request
        return request(action, query)
    if action not in ("status", "rebuild", "search", "explain") or (action == "search") != bool(query):
        raise ValueError("Use /knowledge [status | search WORDS | rebuild | explain].")
    return "/tool " + INSPECT.name + " " + json.dumps({"action": action, "query": query}, ensure_ascii=False)


def ranked(entries, keywords, query, vectors, action="search"):
    """Keep exact names first. Blend reciprocal keyword rank with strong cosine matches."""
    start = perf_counter()
    stats = {"mode": "keyword", "model": None}
    similarities = {}
    if vectors and (action != "search" or (entries and query.strip())):
        similarities, stats = vectors.search(entries, query, action)
    order = {name: i for i, name in enumerate(keywords, 1)}
    candidates = list(dict.fromkeys([*keywords, *similarities]))
    literal = query.strip().casefold()

    def score(name):
        if name.casefold() == literal:
            return 100
        keyword = 2 / (1 + order[name]) if name in order else 0
        semantic = 1.75 * similarities.get(name, 0)
        return keyword + semantic

    if similarities:
        candidates.sort(key=lambda n: (-score(n), n))
    hits = [{"name": n, "keyword_rank": order.get(n),
             "similarity": round(similarities[n], 4) if n in similarities else None,
             "exact": n.casefold() == literal} for n in candidates[:10]]
    stats.update(available=len(entries), keyword_hits=len(order), semantic_hits=len(similarities),
                 elapsed_ms=round((perf_counter() - start) * 1000))
    return candidates, {"stats": stats, "matches": hits}


def bounded_result(result):
    """Keep the tool journal parseable even when indexes or job receipts are large."""
    def size():
        return len(json.dumps(result, ensure_ascii=False))
    if not isinstance(result, dict) or size() <= 12000:
        return result
    result["truncated"] = True
    for field in ("events", "jobs", "pages"):
        rows = result.get(field)
        while isinstance(rows, list) and len(rows) > 1 and size() > 11500:
            rows.pop()
    passage = result.get("compiled", result)
    while passage.get("context") and size() > 11500:
        passage["context"] = passage["context"][:len(passage["context"]) // 2]
    if size() > 12000:
        return {"error": "The result exceeds the journal limit. Narrow the query or request a specific ID."}
    return result


def record_selection(report, kind, result, count):
    """Limit journal explanations to selected names and numeric signals, without queries or page bodies."""
    stats = result["stats"]
    report[kind + "_ranking"] = {**result, "matches": result["matches"][:count]}
    for key in ("keyword_hits", "semantic_hits", "elapsed_ms", "embedding_tokens", "cached", "embedded", "pending"):
        report[kind + "_" + key] = stats.get(key, 0)
    report[kind + "_fallback"] = int(bool(stats.get("problem")))
    report[kind + "_semantic_selected"] = sum(m["similarity"] is not None for m in result["matches"][:count])


def inspect_knowledge(skills, wiki, previous, action, query=""):
    if action == "explain":
        return {"action": action, **{k: previous[k + "_ranking"] for k in ("skill", "wiki")
                                     if k + "_ranking" in previous}}
    if (action == "search") != bool(query.strip()):
        return {"error": "Supply a query only for search."}
    result = {"action": action}
    if skills:
        result["skill"] = skills.find(query, action=action)[1]
    if wiki:
        try:
            result["wiki"] = wiki.find(query, action=action)[1]
        except (OSError, ValueError):
            result["wiki"] = {"stats": {"mode": "unavailable", "problem": "wiki unavailable"}, "matches": []}
    return result
