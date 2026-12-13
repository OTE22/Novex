"""Local embedding inference. No forwarding, redirects, cloud model selection or model installation."""
import json
from time import monotonic

import httpx


class OllamaEmbeddings:
    """Encode local knowledge with a loopback Ollama model, pinning the cache to its installed digest."""

    def __init__(self, model, *, transport=None):
        self.model = model
        self.transport = transport
        self._revision = None
        self._expires = 0

    def _request(self, path, timeout, payload=None):
        with httpx.Client(base_url="http://127.0.0.1:11434", trust_env=False, follow_redirects=False,
                          transport=self.transport, timeout=httpx.Timeout(timeout, connect=0.5)) as client:
            with client.stream("POST" if payload else "GET", path, json=payload) as response:
                response.raise_for_status()
                data = bytearray()
                for part in response.iter_bytes():
                    data.extend(part)
                    if len(data) > 2_000_000:
                        raise ValueError("Oversized local embedding response.")
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError("Invalid local embedding response.")
        return result

    def fingerprint(self):
        if self._revision and self._expires > monotonic():
            return self._revision
        models = self._request("/api/tags", 1)["models"]
        for record in models:
            if record["name"] in (self.model, self.model + ":latest") and record.get("digest"):
                self._revision = f"ollama/v1/{self.model}/{record['digest']}"
                self._expires = monotonic() + 30
                return self._revision
        raise LookupError("Embedding model is not installed locally.")

    def embed(self, texts, *, query, timeout):
        if self.model.startswith("nomic-embed-text"):
            prefix = "search_query: " if query else "search_document: "
        else:
            prefix = "task: search result | query: " if query else "title: none | text: "
        result = self._request("/api/embed", timeout,
                               {"model": self.model, "input": [prefix + text for text in texts]})
        count = result.get("prompt_eval_count", 0)
        return result["embeddings"], count if type(count) is int and count >= 0 else 0
