"""Model adapter for compatible chat-completions endpoints, including streamed tool calls."""
import json
import httpx

from voice_agent.infrastructure.mcp.registry import bearer_headers


class ChatModel:
    """Streams model text and assembles complete function arguments before validation."""

    def __init__(self, config):
        self.config = config

    def respond(self, messages, tools, on_text=None):
        request = {"model": self.config.model, "messages": messages}
        if tools:
            request.update(tools=[{"type": "function", "function": {
                "name": tool.name, "description": tool.description, "parameters": tool.schema
            }} for tool in tools.values()], parallel_tool_calls=False)
        if on_text and self.config.streaming:
            request["stream"] = True
            with httpx.stream("POST", self.config.url, json=request, headers=bearer_headers(self.config.token_env),
                              timeout=45) as response:
                response.raise_for_status()
                if "text/event-stream" in response.headers.get("content-type", ""):
                    return self._stream(response.iter_lines(), on_text)
                data = json.loads(response.read())
        else:
            response = httpx.post(self.config.url, json=request, headers=bearer_headers(self.config.token_env), timeout=45)
            response.raise_for_status()
            data = response.json()
        message = data["choices"][0]["message"]
        message["usage"] = data.get("usage") or {}
        if len(message.get("tool_calls") or []) > 1:
            raise ValueError("Model requested multiple tools in a single step.")
        return message

    @staticmethod
    def _stream(lines, on_text):
        text = pending = name = arguments = identifier = ""
        usage = {}
        finished = False
        for line in lines:
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                finished = True
                break
            item = json.loads(payload)
            usage = item.get("usage") or usage
            if not item.get("choices"):
                continue
            choice = item["choices"][0]
            delta = choice.get("delta", {})
            chunk = delta.get("content") or ""
            text += chunk
            pending += chunk
            if len(text) > 32000:
                raise ValueError("Model output budget exceeded.")
            if pending.strip() and (pending.rstrip().endswith((".", "!", "?", "؟", "。")) or len(pending) >= 200):
                on_text(pending)
                pending = ""
            for call in delta.get("tool_calls") or []:
                if call.get("index", 0) != 0:
                    raise ValueError("Only one tool call per step is supported.")
                identifier += call.get("id") or ""
                name += call.get("function", {}).get("name") or ""
                arguments += call.get("function", {}).get("arguments") or ""
                if len(arguments) > 16000:
                    raise ValueError("Tool arguments exceed the per-call budget.")
            finished = finished or choice.get("finish_reason") in {"stop", "tool_calls"}
        if not finished:
            raise ValueError("Model stream ended before completion.")
        if pending.strip():
            on_text(pending)
        calls = [{"type":"function", "id":identifier, "function":{"name":name, "arguments":arguments}}] if name else []
        return {"content":text, "tool_calls":calls, "usage":usage}


class FallbackModel:
    """Retries explicitly configured model providers until the first visible text is emitted."""

    def __init__(self, providers):
        self.providers = tuple(providers)

    def select(self, name):
        matches = [model for model in self.providers if model.config.model == name]
        if len(matches) != 1:
            raise ValueError("Choose a unique configured model.")
        chosen = matches[0]
        self.providers = (chosen, *(p for p in self.providers if p is not chosen))

    def respond(self, messages, tools, on_text=None):
        emitted = False
        def emit(text):
            nonlocal emitted
            emitted = True
            on_text(text)
        for index, model in enumerate(self.providers):
            try:
                return model.respond(messages, tools, emit if on_text else None)
            except httpx.HTTPStatusError as exc:
                if emitted or index == len(self.providers)-1 or (exc.response.status_code < 500 and exc.response.status_code != 429):
                    raise
            except httpx.TransportError:
                if emitted or index == len(self.providers)-1:
                    raise
