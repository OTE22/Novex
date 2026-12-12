"""The model sees the screenshots its tools return; a model that cannot view images gets a note instead."""
import base64
import json

from voice_agent.application.ports import Tool
from voice_agent.application.vision import OMITTED, request_images, screenshot_message, without_images
from voice_agent.infrastructure.llm.chat import FallbackModel

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()


class Camera:
    """A registry with one read tool that returns a screenshot artifact, as browser MCP servers do."""

    tool = Tool("cam__shot", "Take a screenshot", {"type": "object", "properties": {}}, "read", "cam-v1")

    def discover(self):
        return {self.tool.name: self.tool}

    def invoke(self, tool, arguments):
        return {"content": ["Took a screenshot"], "artifacts": [{"name": "shot.png", "base64": PNG}]}


class Looker:
    def __init__(self):
        self.calls = []

    def respond(self, messages, tools, emit=None):
        self.calls.append(messages)
        if len(self.calls) == 1:
            return {"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "cam__shot", "arguments": "{}"}}]}
        return {"content": "The button overlaps the title."}


def run(tmp_path, vision):
    from voice_agent.bootstrap import build_harness
    h = build_harness(tmp_path)
    h.registry, h.model, h.vision = Camera(), Looker(), vision
    sid = h.start("local", "UTC", "s")["id"]
    h.turn("local", sid, "Does the page look right?", 0, "ask")
    while h.dispatch_one():
        pass
    state = h.get("local", sid)
    h.store.close()
    return state, h.model.calls


def test_the_next_model_call_sees_the_screenshot_but_the_history_does_not_keep_it(tmp_path):
    state, calls = run(tmp_path, "auto")
    assert state["message"] == "The button overlaps the title." and len(calls) == 2
    shown = calls[1][-1]
    assert shown["role"] == "user" and shown["content"][0]["type"] == "text"
    assert shown["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64," + PNG}}
    # The image travels with that call only: not in the stored history and not in the context gauge.
    assert PNG not in json.dumps(state["history"]) and state["context_characters"] < 5000


def test_vision_off_sends_no_images(tmp_path):
    _, calls = run(tmp_path, "off")
    assert not any(isinstance(m.get("content"), list) for m in calls[1])


def test_only_the_newest_screenshots_of_the_current_request_are_used():
    def tool(*names):
        return {"role": "tool", "content": json.dumps({"artifacts": [{"id": n, "name": n} for n in names]})}
    history = [{"role": "user", "content": "first"}, tool("old.png"),
               {"role": "user", "content": "second"}, tool("a.png", "notes.txt"), tool("b.jpg"), tool("c.webp")]
    assert [a["id"] for a in request_images(history)] == ["b.jpg", "c.webp"]
    assert screenshot_message(history, lambda key: (_ for _ in ()).throw(KeyError(key))) is None


class Route:
    def __init__(self, selector):
        self.selector, self.seen = selector, None

    def respond(self, messages, tools, on_text=None):
        self.seen = messages
        return {"content": "ok"}


def test_a_model_without_image_input_gets_a_note_instead():
    message = {"role": "user", "content": [{"type": "text", "text": "look"},
                                            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}
    route = Route("local/text-only")
    FallbackModel([route]).respond([{"role": "user", "content": "hi"}, message], {})
    assert route.seen[-1] == {"role": "user", "content": OMITTED}
    forced = FallbackModel([Route("local/llava")])
    forced.force_images = True
    forced.respond([message], {})
    assert forced.providers[0].seen == [message]
    assert without_images([{"role": "user", "content": "plain"}]) == [{"role": "user", "content": "plain"}]


def test_fallbacks_that_can_view_images_are_tried_first_for_screenshots():
    import httpx

    class Down(Route):
        def respond(self, messages, tools, on_text=None):
            request = httpx.Request("POST", "https://example.org")
            raise httpx.HTTPStatusError("busy", request=request, response=httpx.Response(503, request=request))

    primary, text_only, vision = Down("p/vl"), Route("p/text"), Route("p/vision")
    model = FallbackModel([primary, text_only, vision])
    model.info = lambda selector: {"images": selector != "p/text"}
    message = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}
    reply = model.respond([message], {})
    assert reply["served_by"] == "p/vision" and reply["images_viewed"] is True and text_only.seen is None
    # Without screenshots the configured order is unchanged.
    assert model.respond([{"role": "user", "content": "hi"}], {})["served_by"] == "p/text"
