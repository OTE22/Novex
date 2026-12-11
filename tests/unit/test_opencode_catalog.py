"""OpenCode Zen listings keep only chat-completions models and mark free, tool-capable rows."""
import httpx
import pytest

from voice_agent.infrastructure.llm import catalog as catalog_module
from voice_agent.infrastructure.llm.catalog import ProviderCatalog
from voice_agent.infrastructure.llm.chat import FallbackModel


ZEN = {"object": "list", "data": [
    {"id": "big-pickle", "name": "Big Pickle", "capabilities": {"tools": {"supported": True}},
     "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}},
     "api": {"chat-completions": {"base_url": "https://opencode.ai/inference/openai/v1"}}},
    {"id": "glm-5.3-flash", "name": "GLM-5.3-Flash", "capabilities": {"tools": {"supported": True}},
     "cost": {"text": {"input": {"price": 0.15}, "output": {"price": 0.5}}},
     "api": {"chat-completions": {}}},
    {"id": "claude-opus-5-5", "name": "Claude Opus 5.5", "capabilities": {"tools": {"supported": True}},
     "api": {"messages": {}}},
]}


def test_opencode_catalog_is_public_and_filters_wire_protocols(monkeypatch):
    seen = []
    def handler(request):
        seen.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(200, json=ZEN)
    real = httpx.Client
    monkeypatch.setattr(catalog_module.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    rows = ProviderCatalog({}).models("opencode")
    assert seen == [("https://opencode.ai/zen/v1/models", None)]
    assert rows == [{"id": "opencode/big-pickle", "name": "Big Pickle", "tools": True, "free": True},
                    {"id": "opencode/glm-5.3-flash", "name": "GLM-5.3-Flash", "tools": True}]
    route = ProviderCatalog({}).resolve("opencode/big-pickle")
    assert route.url == "https://opencode.ai/zen/v1/chat/completions" and route.token_env == "OPENCODE_API_KEY"


def test_zai_coding_plan_uses_its_dedicated_endpoint():
    catalog = ProviderCatalog({})
    coding, general = catalog.resolve("zai-coding/glm-5.3-flash"), catalog.resolve("zai/glm-5.3-flash")
    assert coding.url == "https://api.z.ai/api/coding/paas/v4/chat/completions"
    assert general.url == "https://api.z.ai/api/paas/v4/chat/completions"
    assert coding.token_env == general.token_env == "ZAI_API_KEY" and coding.model == "glm-5.3-flash"


class Failing:
    def __init__(self, selector, status):
        self.selector, self.status = selector, status

    def respond(self, messages, tools, on_text=None):
        request = httpx.Request("POST", "https://example.org/v1/chat/completions")
        raise httpx.HTTPStatusError("x", request=request, response=httpx.Response(self.status, request=request))


class Answering:
    selector = "ok"

    def respond(self, messages, tools, on_text=None):
        return {"content": "answered"}


@pytest.mark.parametrize("status", [401, 402, 403, 404])
def test_unusable_route_falls_through_to_the_next_model(status):
    assert FallbackModel([Failing("nokey", status), Answering()]).respond([], {}) == {"content": "answered", "served_by": "ok"}


def test_bad_request_still_stops_the_chain():
    with pytest.raises(ValueError, match="HTTP 400"):
        FallbackModel([Failing("bad", 400), Answering()]).respond([], {})
