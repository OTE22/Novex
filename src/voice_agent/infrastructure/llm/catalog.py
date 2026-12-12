"""Resolve provider-qualified models and discover catalogs without sending inference requests."""
import json
import os
from threading import Lock, Thread
from time import monotonic

import httpx

from voice_agent.config import ModelConfig, ProviderConfig, bearer_headers, loopback_endpoint
from .provider_keys import key_file, read_key, write_key


BUILTINS = {
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "nvidia": ("https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY"),
    "deepseek": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
    "qwen": ("https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "DASHSCOPE_API_KEY"),
    "moonshot": ("https://api.moonshot.ai/v1", "MOONSHOT_API_KEY"),
    "zai": ("https://api.z.ai/api/paas/v4", "ZAI_API_KEY"),
    # GLM Coding Plan keys work only on Z.ai's dedicated coding endpoint.
    "zai-coding": ("https://api.z.ai/api/coding/paas/v4", "ZAI_API_KEY"),
    "minimax": ("https://api.minimax.io/v1", "MINIMAX_API_KEY"),
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "mistral": ("https://api.mistral.ai/openai/v1", "MISTRAL_API_KEY"),
    "xai": ("https://api.x.ai/v1", "XAI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "together": ("https://api.together.ai/v1", "TOGETHER_API_KEY"),
    "opencode": ("https://opencode.ai/zen/v1", "OPENCODE_API_KEY"),
}
# These catalogs list their models without a credential.
PUBLIC_CATALOGS = {"openrouter", "nvidia", "opencode"}

LOCAL_SERVERS = {
    "ollama": "http://127.0.0.1:11434/v1",
    "vllm": "http://127.0.0.1:8000/v1",
    "sglang": "http://127.0.0.1:30000/v1",
}


def free_model(item):
    """Recognize zero prompt and completion prices in OpenRouter and OpenCode Zen catalog entries."""
    pricing = item.get("pricing")
    if isinstance(pricing, dict) and "prompt" in pricing and "completion" in pricing:
        try:
            return float(pricing["prompt"]) == 0 and float(pricing["completion"]) == 0
        except (TypeError, ValueError):
            return False
    text = (item.get("cost") or {}).get("text") if isinstance(item.get("cost"), dict) else None
    if isinstance(text, dict):
        prices = [(text.get(side) or {}).get("price") for side in ("input", "output")]
        return all(isinstance(p, (int, float)) and p == 0 for p in prices)
    return False


def context_window(item):
    """The context length a catalog entry advertises, in tokens, across common catalog shapes."""
    limit = item.get("limit") if isinstance(item.get("limit"), dict) else {}
    top = item.get("top_provider") if isinstance(item.get("top_provider"), dict) else {}
    for value in (item.get("context_length"), item.get("context_window"), limit.get("context"),
                  top.get("context_length"), item.get("max_model_len")):
        if isinstance(value, int) and not isinstance(value, bool) and 1024 <= value <= 100_000_000:
            return value
    return None


def valid_model_id(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable() and not any(c.isspace() for c in value)


class ProviderCatalog:
    """Resolves server-owned provider routes and caches model metadata independently of inference."""

    def __init__(self, overrides, credential_dir=None):
        self.providers = {k: ProviderConfig(base_url=url, token_env=key) for k, (url, key) in BUILTINS.items()}
        self.providers["openrouter"].send_parallel_tool_calls = True
        self.providers["minimax"].options = {"reasoning_split": True}
        self.providers.update(overrides)
        for name, url in LOCAL_SERVERS.items():
            preset = ProviderConfig(base_url=url, send_parallel_tool_calls=name in {"vllm", "sglang"})
            if name in overrides:
                preset = preset.model_copy(update=overrides[name].model_dump(exclude_unset=True))
            self.providers[name] = preset
        self.cache = {}
        self.credential_dir = credential_dir
        self.keys = {}
        if credential_dir is not None:
            for name, provider in self.providers.items():
                if saved := read_key(key_file(credential_dir, name, provider)):
                    self.keys[name] = saved
        self.locks = {name: Lock() for name in self.providers}
        for provider in self.providers.values():
            if provider.models is not None and not all(valid_model_id(m) for m in provider.models):
                raise ValueError("Provider allowlists require nonempty model IDs without spaces.")

    def describe(self):
        return [{"id": name, "token_env": p.token_env, "base_url": p.base_url,
                 "ready": name in self.keys or not p.token_env or bool(os.environ.get(p.token_env))}
                for name, p in sorted(self.providers.items())]

    def headers(self, name):
        if key := self.keys.get(name):
            return {"Authorization": "Bearer " + key}
        return bearer_headers(self.provider(name).token_env)

    def set_key(self, name, value):
        provider = self.provider(name)
        if not provider.token_env:
            raise ValueError("This provider is configured for keyless access.")
        if not isinstance(value, str) or not 1 <= len(value) <= 8192 or not all("!" <= c <= "~" for c in value):
            raise ValueError("Enter an API key without spaces or control characters.")
        with self.locks[name]:
            if self.credential_dir is not None:
                try:
                    write_key(key_file(self.credential_dir, name, provider), value)
                except OSError:
                    raise ValueError("The service could not save the provider key.") from None
            self.keys[name] = value
            self.cache.pop(name, None)

    def provider(self, name):
        if name not in self.providers:
            raise ValueError("Unknown provider. Use /models to list provider IDs.")
        return self.providers[name]

    def resolve(self, selection):
        if isinstance(selection, ModelConfig):
            return selection
        name, _, model = selection.partition("/")
        p = self.provider(name)
        if not valid_model_id(model) or (p.models is not None and model not in p.models):
            raise ValueError("Choose a permitted provider/model-id from the catalog.")
        return ModelConfig(url=p.base_url.rstrip("/") + "/chat/completions", token_env=p.token_env,
                           model=model, streaming=p.streaming, timeout_seconds=p.timeout_seconds,
                           send_parallel_tool_calls=p.send_parallel_tool_calls,
                           stream_usage=p.stream_usage, options=p.options)

    def models(self, name, search=""):
        provider = self.provider(name)
        if provider.models is not None:
            rows = [{"id": m} for m in provider.models]
        elif name in LOCAL_SERVERS:
            rows = self._fetch(name, provider)
        else:
            with self.locks[name]:
                expires, rows = self.cache.get(name, (0, []))
                if monotonic() >= expires:
                    rows = self._fetch(name, provider)
                    self.cache[name] = (monotonic() + 300, rows)
        needle = search.casefold()
        return [dict(row, id=name + "/" + row["id"]) for row in rows
                if needle in row["id"].casefold() or needle in row.get("name", "").casefold()]

    def model_info(self, selector):
        """Return cached facts for provider/model without blocking; a missing catalog is fetched in the background."""
        name, _, model = selector.partition("/")
        if name not in self.providers or not model:
            return None
        expires, rows = self.cache.get(name, (0, None))
        if rows is not None:
            row = next((r for r in rows if r["id"] == model), None)
            if row is not None or monotonic() < expires:
                return row
        provider = self.providers[name]
        if provider.models is None and name not in LOCAL_SERVERS and not self.locks[name].locked():
            def load():
                try:
                    self.models(name)
                except ValueError:
                    # Keep inference independent of catalog availability; retry after the normal cache period.
                    self.cache[name] = (monotonic() + 300, rows or [])
            Thread(target=load, daemon=True, name=f"catalog-{name}").start()
        return None

    def _fetch(self, name, provider):
        base = provider.base_url.rstrip("/")
        public = name in PUBLIC_CATALOGS and base == BUILTINS[name][0]
        headers = ({} if public and name not in self.keys and not os.environ.get(provider.token_env or "")
                   else self.headers(name))
        entries, seen = [], set()
        params, size = {}, 0
        try:
            with httpx.Client(headers=headers, timeout=15, follow_redirects=False,
                              trust_env=not loopback_endpoint(base)) as client:
                while True:
                    with client.stream("GET", base + "/models", params=params) as response:
                        response.raise_for_status()
                        data = bytearray()
                        for chunk in response.iter_bytes(65536):
                            size += len(chunk)
                            if size > 16 * 1024 * 1024:
                                raise ValueError("Provider model catalog exceeds 16 MiB.")
                            data.extend(chunk)
                    payload = json.loads(data)
                    page = payload.get("data") if isinstance(payload, dict) else payload
                    if not isinstance(page, list):
                        raise ValueError(f"{name} returned an unsupported model catalog.")
                    entries.extend(page)
                    if not isinstance(payload, dict):
                        break
                    if cursor := payload.get("nextPageToken"):
                        params = {"pageToken": cursor}
                    elif cursor := payload.get("next_page_token"):
                        params = {"page_token": cursor}
                    elif payload.get("has_more"):
                        cursor = payload.get("last_id") or (page[-1].get("id") if page and isinstance(page[-1], dict) else None)
                        params = {"after": cursor}
                    else:
                        break
                    if not isinstance(cursor, str) or not cursor or cursor in seen or len(seen) >= 99:
                        raise ValueError(f"{name} returned an invalid or excessive catalog continuation.")
                    seen.add(cursor)
        except httpx.HTTPStatusError as exc:
            raise ValueError(f"{name} model listing returned HTTP {exc.response.status_code}. "
                             "Check the server credential or use an exact provider/model-id.") from None
        except (httpx.RequestError, json.JSONDecodeError, UnicodeError):
            if name in LOCAL_SERVERS:
                raise ValueError(f"Cannot read {name} models from {base}/models. Check the model server and its port.") from None
            raise ValueError(f"Cannot read the {name} model catalog. Check the endpoint or use an exact model ID.") from None
        rows = {}
        for item in entries:
            if not isinstance(item, dict) or not valid_model_id(item.get("id")):
                continue
            architecture = item.get("architecture") or {}
            outputs = architecture.get("output_modalities") if isinstance(architecture, dict) else None
            if isinstance(outputs, list) and "text" not in outputs:
                continue
            inputs = architecture.get("input_modalities") if isinstance(architecture, dict) else None
            api = item.get("api")
            if isinstance(api, dict) and "chat-completions" not in api:
                # Gateways such as OpenCode Zen also list models served only through other wire protocols.
                continue
            model = item["id"]
            row = {"id": model, "name": item["name"] if isinstance(item.get("name"), str) else model}
            if isinstance(inputs, list):
                row["images"] = "image" in inputs
            if isinstance(item.get("supported_parameters"), list):
                row["tools"] = "tools" in item["supported_parameters"]
            capabilities = item.get("capabilities")
            if isinstance(capabilities, dict) and isinstance(capabilities.get("tools"), dict):
                row["tools"] = capabilities["tools"].get("supported") is True
            if isinstance(item.get("pricing"), dict):
                rates = {k: v for k, v in item["pricing"].items()
                         if k in {"prompt", "completion"} and isinstance(v, (str, float, int))}
                if len(rates) == 2:
                    row["usd_per_token"] = rates
            if context := context_window(item):
                row["context"] = context
            if free_model(item):
                row["free"] = True
            rows[model] = row
        return [rows[model] for model in sorted(rows)]
