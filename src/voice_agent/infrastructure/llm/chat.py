"""Model adapter for compatible chat-completions endpoints, including streamed tool calls."""
import json
from hashlib import sha256
from threading import Lock
import httpx

from voice_agent.config import bearer_headers, loopback_endpoint
from .continuation import append_reasoning_details, continuation_for, wire_messages


class ChatModel:
    """Streams model text and assembles complete function arguments before validation."""

    def __init__(self, config, selector=None, headers=None):
        self.config = config
        self.selector = selector or config.model
        self.headers = headers or (lambda: bearer_headers(config.token_env))
        self.origin = sha256(json.dumps([self.selector, config.url, config.model, config.token_env]).encode()).hexdigest()

    def respond(self, messages, tools, on_text=None):
        request = {**self.config.options, "model": self.config.model, "messages": wire_messages(messages, self.origin)}
        local = loopback_endpoint(self.config.url)
        transport = {"headers": self.headers(), "trust_env": not local,
                     "timeout": self.config.timeout_seconds or (180 if local else 45)}
        if tools:
            request.update(tools=[{"type": "function", "function": {
                "name": tool.name, "description": tool.description, "parameters": tool.schema
            }} for tool in tools.values()])
            if self.config.send_parallel_tool_calls:
                request["parallel_tool_calls"] = False
        if on_text and self.config.streaming:
            request["stream"] = True
            with httpx.stream("POST", self.config.url, json=request, **transport) as response:
                response.raise_for_status()
                if "text/event-stream" in response.headers.get("content-type", ""):
                    message = self._stream(response.iter_lines(), on_text)
                else:
                    message = self._message(json.loads(response.read()))
        else:
            response = httpx.post(self.config.url, json=request, **transport)
            response.raise_for_status()
            message = self._message(response.json())
        if len(message.get("tool_calls") or []) > 1:
            raise ValueError("Model requested multiple tools in a single step.")
        if continuation := continuation_for(message, self.origin):
            message["_novex_continuation"] = continuation
        return message

    @classmethod
    def from_selection(cls, catalog, selection):
        config = catalog.resolve(selection)
        if isinstance(selection, str):
            provider = selection.split("/", 1)[0]
            return cls(config, selection, headers=lambda: catalog.headers(provider))
        return cls(config)

    @staticmethod
    def _message(data):
        return {**data["choices"][0]["message"], "usage": data.get("usage") or {}}

    @staticmethod
    def _stream(lines, on_text):
        text = pending = name = arguments = identifier = ""
        usage = {}
        reasoning, details, private_size = [], {}, 0
        call_extra = {}
        finished = False
        for line in lines:
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                finished = True
                break
            item = json.loads(payload)
            if item.get("error"):
                raise ValueError("The model provider reported a streaming error.")
            usage = item.get("usage") or usage
            if not item.get("choices"):
                continue
            choice = item["choices"][0]
            delta = choice.get("delta", {})
            if delta.get("reasoning_content") or delta.get("reasoning_details"):
                private_size += len(json.dumps([delta.get("reasoning_content"), delta.get("reasoning_details")]))
                if private_size > 256_000:
                    raise ValueError("Model tool continuation exceeded the size limit.")
                if delta.get("reasoning_content"):
                    reasoning.append(delta["reasoning_content"])
                if delta.get("reasoning_details"):
                    append_reasoning_details(details, delta["reasoning_details"])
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
                if isinstance(call.get("extra_content"), dict):
                    call_extra.update(call["extra_content"])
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
        if calls and call_extra:
            calls[0]["extra_content"] = call_extra
        message = {"content":text, "tool_calls":calls, "usage":usage}
        if calls and reasoning:
            message["reasoning_content"] = "".join(reasoning)
        if calls and details:
            message["reasoning_details"] = [details[i] for i in sorted(details)]
        return message


class FallbackModel:
    """Selects the shared model and retries only configured fallbacks before any visible text."""

    def __init__(self, providers, catalog=None):
        self.providers = tuple(providers)
        self.configured = self.providers
        self.catalog = catalog
        self._lock = Lock()

    def select(self, name):
        with self._lock:
            matches = [m for m in self.configured if m.selector == name]
            if len(matches) > 1:
                raise ValueError("Ambiguous model ID. Configure distinct provider/model-id selections.")
            if matches:
                chosen = matches[0]
                remaining = [m for m in self.configured if m is not chosen]
            elif self.catalog and "/" in name:
                chosen = ChatModel.from_selection(self.catalog, name)
                remaining = self.configured[1:]
            else:
                raise ValueError("Choose a configured model or use provider/model-id.")
            chosen.headers()
            self.providers = (chosen, *remaining)

    def settings(self):
        providers = self.providers
        return {"model": providers[0].selector if providers else None,
                "fallbacks": [m.selector for m in providers[1:]]}

    def respond_to_session(self, messages, tools, on_text, store, owner, sid):
        ids = [call["id"] for m in messages for call in m.get("tool_calls", [])]
        private = store.model_continuations(owner, sid, ids)
        prepared = []
        for message in messages:
            calls = message.get("tool_calls")
            if calls and calls[0]["id"] in private:
                message = {**message, "_novex_continuation": private[calls[0]["id"]]}
            prepared.append(message)
        return self.respond(prepared, tools, on_text)

    def respond(self, messages, tools, on_text=None):
        emitted = False
        def emit(text):
            nonlocal emitted
            emitted = True
            on_text(text)
        providers = self.providers
        if not providers:
            raise ValueError("Configure a language model or invoke an external tool using /tool NAME {}.")
        for index, model in enumerate(providers):
            try:
                return model.respond(messages, tools, emit if on_text else None)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if emitted or index == len(providers)-1 or (status < 500 and status != 429):
                    raise ValueError(f"Model {model.selector} returned HTTP {status}. Check model access, balance and request support.") from None
            except httpx.TransportError:
                if emitted or index == len(providers)-1:
                    raise
