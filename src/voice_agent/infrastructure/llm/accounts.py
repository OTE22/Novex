"""Read provider account limits, such as OpenRouter credit and tier, for the operator's usage view."""
from threading import Lock
from time import monotonic

import httpx

from voice_agent.config import MissingCredential

KEY_URL = "https://openrouter.ai/api/v1/key"
_cache, _lock = {}, Lock()


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def openrouter_account(headers, fetch=httpx.get):
    """Return credit used, limit, remaining and tier for the configured OpenRouter key; never the key itself."""
    response = fetch(KEY_URL, headers=headers, timeout=10)
    response.raise_for_status()
    data = (response.json() or {}).get("data") or {}
    return {"provider": "openrouter", "free_tier": data.get("is_free_tier") is True,
            "usage_usd": _number(data.get("usage")), "limit_usd": _number(data.get("limit")),
            "remaining_usd": _number(data.get("limit_remaining"))}


def provider_accounts(model, fetch=httpx.get, ttl=60):
    """Accounts for providers used by the configured models. Failures are reported per provider, not raised."""
    providers = {m.selector.split("/", 1)[0] for m in model.providers if isinstance(m.selector, str)}
    rows = []
    if "openrouter" in providers:
        with _lock:
            expires, row = _cache.get("openrouter", (0, None))
            if monotonic() >= expires:
                try:
                    row = openrouter_account(model.catalog.headers("openrouter"), fetch)
                except MissingCredential:
                    row = {"provider": "openrouter", "error": "No OpenRouter key is configured."}
                except (httpx.HTTPError, ValueError):
                    row = {"provider": "openrouter", "error": "OpenRouter did not return account details."}
                _cache["openrouter"] = (monotonic() + ttl, row)
        rows.append(row)
    return {"accounts": rows}
