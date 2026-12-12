"""Normalize provider token reports, price them, and check operator budgets. Pure functions over session data."""


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def normalize_usage(raw):
    """Map an OpenAI-compatible usage object to input, output, reasoning and cached tokens plus any reported cost."""
    raw = raw if isinstance(raw, dict) else {}
    output_details = raw.get("completion_tokens_details") or raw.get("output_tokens_details") or {}
    input_details = raw.get("prompt_tokens_details") or raw.get("input_tokens_details") or {}
    usage = {
        "input": _count(raw.get("prompt_tokens", raw.get("input_tokens"))),
        "output": _count(raw.get("completion_tokens", raw.get("output_tokens"))),
        "reasoning": _count(output_details.get("reasoning_tokens") if isinstance(output_details, dict) else None),
        "cached": _count(input_details.get("cached_tokens") if isinstance(input_details, dict) else None),
        "reported": bool(raw),
    }
    reported_total = _count(raw.get("total_tokens"))
    usage["total"] = max(reported_total, usage["input"] + usage["output"])
    cost = raw.get("cost")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
        usage["cost"] = float(cost)
    return usage


def is_free(selector, info=None):
    """A model is free when its catalog prices are zero or its ID carries a free suffix."""
    if info and info.get("free"):
        return True
    name = selector if isinstance(selector, str) else ""
    return name.endswith((":free", "-free")) or name.split("/")[-1] == "big-pickle"


def price(usage, selector, info=None):
    """Return (cost in USD, source). Provider-reported cost wins, then catalog prices; unknown stays None."""
    if "cost" in usage:
        return usage["cost"], "provider"
    if is_free(selector, info):
        return 0.0, "free"
    rates = (info or {}).get("usd_per_token") or {}
    try:
        prompt, completion = float(rates["prompt"]), float(rates["completion"])
    except (KeyError, TypeError, ValueError):
        return None, "unknown"
    return usage["input"] * prompt + usage["output"] * completion, "catalog"


def record_call(state, reply, selector, info, elapsed_ms, thinking_ms=0):
    """Add one model call to the session totals, the current turn and the last-call summary."""
    usage = normalize_usage(reply.get("usage"))
    cost, source = price(usage, selector, info)
    call = {"model": selector, "input": usage["input"], "output": usage["output"], "reasoning": usage["reasoning"],
            "cached": usage["cached"], "cost": cost, "cost_source": source, "ms": round(elapsed_ms),
            "thinking_ms": round(thinking_ms), "reported": usage["reported"], "free": is_free(selector, info)}
    if info and isinstance(info.get("context"), int):
        call["context_window"] = info["context"]
    if isinstance(reply.get("images_viewed"), bool):
        call["images_viewed"] = reply["images_viewed"]
    state["last_call"] = call
    turn = sum(m.get("role") == "user" for m in state.get("history", []))
    current = state.get("turn_usage")
    if not isinstance(current, dict) or current.get("turn") != turn:
        current = {"turn": turn, "calls": 0, "input": 0, "output": 0, "reasoning": 0, "cached": 0, "ms": 0}
    totals = state.setdefault("usage", {})
    for bucket in (current, totals):
        bucket["calls"] = bucket.get("calls", 0) + 1
        for field in ("input", "output", "reasoning", "cached"):
            bucket[field] = bucket.get(field, 0) + call[field]
        if cost is not None:
            bucket["cost"] = bucket.get("cost", 0.0) + cost
        elif bucket is totals:
            totals["unpriced_calls"] = totals.get("unpriced_calls", 0) + 1
    current["ms"] += call["ms"]
    # Older clients read the provider field names, so keep them in step.
    totals["prompt_tokens"] = totals.get("prompt_tokens", 0) + usage["input"]
    totals["completion_tokens"] = totals.get("completion_tokens", 0) + usage["output"]
    totals["total_tokens"] = totals.get("total_tokens", 0) + usage["total"]
    state["turn_usage"] = current
    return call


def budget_stop(state, budget):
    """Return why the next model call would exceed the operator's budget, or None to proceed."""
    if not budget:
        return None
    raises = 1 + state.get("budget_raises", 0)
    totals, turn = state.get("usage") or {}, state.get("turn_usage") or {}
    current_turn = sum(m.get("role") == "user" for m in state.get("history", []))
    turn_tokens = turn.get("input", 0) + turn.get("output", 0) if turn.get("turn") == current_turn else 0
    checks = (("session_usd", totals.get("cost", 0.0), "${:.4f} spent of the ${:.4f} session budget"),
              ("session_tokens", totals.get("input", 0) + totals.get("output", 0), "{:,} tokens used of the {:,} session budget"),
              ("turn_tokens", turn_tokens, "{:,} tokens used of the {:,} budget for one request"))
    for key, used, text in checks:
        limit = budget.get(key)
        if limit is not None and used >= limit * raises:
            return text.format(used, limit * raises)
    return None
