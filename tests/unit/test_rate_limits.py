"""Rate-limited models wait briefly, then fail over, and say why when nothing is left."""
import time

import httpx
import pytest

from voice_agent.infrastructure.llm.chat import FallbackModel


def limited(headers=None):
    request = httpx.Request("POST", "https://example.org/v1/chat/completions")
    response = httpx.Response(429, headers=headers or {}, request=request)
    return httpx.HTTPStatusError("rate limited", request=request, response=response)


class Scripted:
    def __init__(self, selector, outcomes):
        self.selector = selector
        self.outcomes = list(outcomes)
        self.calls = 0

    def respond(self, messages, tools, on_text=None):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_short_limit_retries_the_same_model():
    waits = []
    model = Scripted("a", [limited({"retry-after": "2"}), limited(), {"content": "ok"}])
    assert FallbackModel([model], sleep=waits.append).respond([], {}) == {"content": "ok", "served_by": model.selector}
    assert waits == [2.0, 10] and model.calls == 3


def test_long_limit_fails_over_without_waiting():
    waits = []
    reset = str(int((time.time() + 3600) * 1000))
    first = Scripted("a", [limited({"x-ratelimit-reset": reset})])
    second = Scripted("b", [{"content": "from b"}])
    assert FallbackModel([first, second], sleep=waits.append).respond([], {}) == {"content": "from b", "served_by": second.selector}
    assert waits == [] and first.calls == 1


def test_exhausted_limit_names_the_cause():
    model = Scripted("free", [limited(), limited(), limited()])
    with pytest.raises(ValueError, match="rate-limited"):
        FallbackModel([model], sleep=lambda seconds: None).respond([], {})
    assert model.calls == 3


def test_fallback_without_its_key_is_skipped():
    """A live chain failed when a rate-limited primary fell back to a route whose key was unset."""
    from voice_agent.config import MissingCredential
    first = Scripted("a/m", [limited({"Retry-After": "3600"})])
    keyless = Scripted("zai/glm", [MissingCredential("Set the credential environment variable ZAI_API_KEY.")])
    third = Scripted("c/m", [{"content": "from c"}])
    assert FallbackModel([first, keyless, third], sleep=lambda s: None).respond([], {}) == {"content": "from c", "served_by": "c/m"}
    only = Scripted("zai/glm", [MissingCredential("Set the credential environment variable ZAI_API_KEY.")])
    with pytest.raises(MissingCredential):
        FallbackModel([only]).respond([], {})
