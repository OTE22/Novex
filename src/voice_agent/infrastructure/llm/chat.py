"""Model adapter for compatible chat-completions endpoints, including streamed tool calls."""
import json
from hashlib import sha256
from threading import Lock
import time

import httpx

from voice_agent.config import MissingCredential, bearer_headers, loopback_endpoint
from voice_agent.domain.entities.agent_task import MAX_TOOL_BATCH
from .continuation import append_reasoning_details, continuation_for, wire_messages
from voice_agent.application.vision import has_images, without_images


class ChatModel:
    """Streams model text and assembles complete function arguments before validation."""

    def __init__(self, config, selector=None, headers=None):
        self.config = config
        self.selector = selector or config.model
        self.headers = headers or (lambda: bearer_headers(config.token_env))
        self.origin = sha256(json.dumps([self.selector, config.url, config.model, config.token_env]).encode()).hexdigest()

    def respond(self, messages, tools, on_text=None, on_progress=None):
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
        if (on_text or on_progress) and self.config.streaming:
            request["stream"] = True
            if self.config.stream_usage:
                request["stream_options"] = {"include_usage": True}
            with httpx.stream("POST", self.config.url, json=request, **transport) as response:
                response.raise_for_status()
                if "text/event-stream" in response.headers.get("content-type", ""):
                    message = self._stream(response.iter_lines(), on_text or (lambda text: None), on_progress)
                else:
                    message = self._message(json.loads(response.read()))
        else:
            response = httpx.post(self.config.url, json=request, **transport)
            response.raise_for_status()
            message = self._message(response.json())
        calls = message.get("tool_calls") or []
        if len(calls) > MAX_TOOL_BATCH:
            raise ValueError(f"The provider requested more than {MAX_TOOL_BATCH} tools in one response.")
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
    def _stream(lines, on_text, on_progress=None):
        text = pending = ""
        usage = {}
        reasoning, details, private_size = [], {}, 0
        indexed_calls = {}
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
            if on_progress:
                report_progress(delta, on_progress)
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
            for position, call in enumerate(delta.get("tool_calls") or []):
                index = call.get("index", position)
                if type(index) is not int or not 0 <= index < MAX_TOOL_BATCH:
                    raise ValueError("Invalid tool index or oversized model response batch.")
                entry = indexed_calls.setdefault(index, {"type": "function", "id": "", "function": {"name": "", "arguments": ""}})
                entry["id"] += call.get("id") or ""
                if isinstance(call.get("extra_content"), dict):
                    entry.setdefault("extra_content", {}).update(call["extra_content"])
                function = call.get("function") or {}
                entry["function"]["name"] += function.get("name") or ""
                entry["function"]["arguments"] += function.get("arguments") or ""
                if len(entry["function"]["arguments"]) > 16000:
                    raise ValueError("Tool arguments exceed the per-call budget.")
            finished = finished or choice.get("finish_reason") in {"stop", "tool_calls"}
        if not finished:
            raise ValueError("Model stream ended before completion.")
        if pending.strip():
            on_text(pending)
        if sorted(indexed_calls) != list(range(len(indexed_calls))) or any(
                not c["function"]["name"] for c in indexed_calls.values()):
            raise ValueError("The provider sent an incomplete tool batch.")
        calls = [indexed_calls[i] for i in sorted(indexed_calls)]
        message = {"content":text, "tool_calls":calls, "usage":usage}
        if calls and reasoning:
            message["reasoning_content"] = "".join(reasoning)
        if calls and details:
            message["reasoning_details"] = [details[i] for i in sorted(details)]
        return message


RATE_LIMIT_WAITS = (4, 10)
MAX_RATE_LIMIT_WAIT = 30


def rate_limit_wait(response, attempt):
    """Return seconds to wait before retrying a 429, or None when the limit will not clear soon."""
    if attempt >= len(RATE_LIMIT_WAITS):
        return None
    wait = RATE_LIMIT_WAITS[attempt]
    try:
        if (after := response.headers.get("retry-after")) is not None:
            wait = float(after)
        elif (reset := response.headers.get("x-ratelimit-reset")) is not None:
            # OpenRouter reports the reset as epoch milliseconds.
            wait = float(reset) / 1000 - time.time()
    except ValueError:
        pass
    return max(wait, 1) if wait <= MAX_RATE_LIMIT_WAIT else None


def visible_reasoning(delta):
    """Readable thinking text in one stream delta, across OpenRouter, DeepSeek-style and detail-block formats."""
    if isinstance(delta.get("reasoning"), str):
        return delta["reasoning"]
    if isinstance(delta.get("reasoning_content"), str):
        return delta["reasoning_content"]
    parts = []
    for block in delta.get("reasoning_details") or []:
        if isinstance(block, dict):
            text = block.get("text") if isinstance(block.get("text"), str) else block.get("summary")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


def report_progress(delta, on_progress):
    """Forward thinking, answer and tool-argument sizes; a progress failure never affects the model call."""
    try:
        event = {}
        if thinking := visible_reasoning(delta):
            event["thinking"] = thinking
        if isinstance(delta.get("content"), str) and delta["content"]:
            event["output"] = delta["content"]
        arguments = "".join((c.get("function") or {}).get("arguments") or "" for c in delta.get("tool_calls") or []
                            if isinstance(c, dict))
        if arguments:
            event["tool"] = arguments
        if event:
            on_progress(event)
    except Exception:
        pass


class FallbackModel:
    """Selects the shared model and retries only configured fallbacks before any visible text."""

    def __init__(self, providers, catalog=None, sleep=time.sleep):
        self.providers = tuple(providers)
        self.configured = self.providers
        self.router = None
        self.catalog = catalog
        self.sleep = sleep
        self._lock = Lock()
        # vision "on": send images even when the catalog does not list image input (for example local servers).
        self.force_images = False

    def accepts_images(self, selector):
        if self.force_images:
            return True
        info = self.info(selector)
        if info is None and self.catalog is not None and "/" in selector:
            # The catalog loads in the background after startup; a request carrying screenshots waits for it
            # once rather than wrongly treating a vision model as text-only.
            try:
                self.catalog.models(selector.split("/", 1)[0])
            except Exception:
                return False
            info = self.info(selector)
        return bool(info and info.get("images") is True)

    def select(self, name):
        if self.router:
            raise ValueError("Disable managed routing in the profile before changing providers.")
        with self._lock:
            matches = [m for m in self.configured if m.selector == name]
            if len(matches) > 1:
                raise ValueError("Ambiguous model ID. Configure distinct provider/model-id selections.")
            if matches:
                chosen = matches[0]
                remaining = [m for m in self.configured if m is not chosen]
            elif self.catalog and "/" in name:
                chosen = ChatModel.from_selection(self.catalog, name)
                # Configured models stay available as fallbacks behind a model chosen at runtime.
                remaining = [m for m in self.configured if m.selector != name]
            else:
                raise ValueError("Choose a configured model or use provider/model-id.")
            chosen.headers()
            self.providers = (chosen, *remaining)

    def settings(self):
        providers = self.providers
        return {"model": providers[0].selector if providers else None,
                **({"routing": self.router.policy.mode, "rollout": self.router.policy.percent} if self.router else {}),
                "fallbacks": [m.selector for m in providers[1:]]}

    def info(self, selector):
        """Cached catalog facts (context window, prices, free flag) for a provider/model selector, if known."""
        if self.catalog is None or not isinstance(selector, str):
            return None
        return self.catalog.model_info(selector)

    def eligible(self, routing):
        """Providers a session may use. "local" admits loopback models only, fallbacks included, never widening."""
        if routing != "local":
            return self.providers
        from voice_agent.config import loopback_endpoint
        local = tuple(p for p in self.providers if loopback_endpoint(p.config.url))
        if not local:
            raise ValueError("This session is limited to local models and none is configured. "
                             "Add a loopback model or use /model auto off.")
        return local

    def respond_to_session(self, messages, tools, on_text, store, owner, sid, on_progress=None, routing=None):
        ids = [call["id"] for m in messages for call in m.get("tool_calls", [])]
        private = store.model_continuations(owner, sid, ids)
        prepared = []
        for message in messages:
            calls = message.get("tool_calls")
            if calls and calls[0]["id"] in private:
                message = {**message, "_novex_continuation": private[calls[0]["id"]]}
            prepared.append(message)
        providers = self.eligible(routing)
        ranked = routing in {"quality", "balanced", "economy"}
        if ranked and not self.router:
            raise ValueError("Automatic routing needs an approved routing policy in the profile. Use /model auto off.")
        if self.router and not has_images(prepared):
            # An explicit /model auto choice opts this session in, whatever the rollout percentage.
            mode = routing if ranked else None
            order, task = self.router.order(providers, sid, prepared, mode=mode, force=ranked)
            reply = self.respond(prepared, tools, on_text, on_progress, order=order)
            return {**reply, "routing": {"task": task, "classifier": self.router.policy.sha256,
                                         "mode": mode or self.router.policy.mode,
                                         **({"requested": routing} if routing else {})}}
        if routing:
            reply = self.respond(prepared, tools, on_text, on_progress, order=providers)
            return {**reply, "routing": {"task": None, "mode": "configured", "requested": routing}}
        return self.respond(prepared, tools, on_text, on_progress)

    def respond(self, messages, tools, on_text=None, on_progress=None, *, order=None):
        emitted = False
        def emit(text):
            nonlocal emitted
            emitted = True
            on_text(text)
        providers = self.providers if order is None else order
        if not providers:
            raise ValueError("Configure a language model or invoke an external tool using /tool NAME {}.")
        images = has_images(messages)
        if images and len(providers) > 2:
            # With screenshots attached, fallbacks that can view them are tried before those that cannot;
            # each group keeps its configured order and the selected primary model stays first.
            rest = providers[1:]
            providers = (providers[0], *[m for m in rest if self.accepts_images(m.selector)],
                         *[m for m in rest if not self.accepts_images(m.selector)])
        for index, model in enumerate(providers):
            last = index == len(providers) - 1
            # A fallback that cannot view images gets a text note in place of the screenshots.
            viewed = images and self.accepts_images(model.selector)
            sent = without_images(messages) if images and not viewed else messages
            for attempt in range(len(RATE_LIMIT_WAITS) + 1):
                try:
                    if on_progress:
                        on_progress({"model": model.selector})
                        reply = model.respond(sent, tools, emit if on_text else None, on_progress)
                    else:
                        reply = model.respond(sent, tools, emit if on_text else None)
                    return {**reply, "served_by": model.selector, **({"images_viewed": viewed} if images else {})}
                except httpx.HTTPStatusError as exc:
                    status = exc.response.status_code
                    if status == 429 and not emitted:
                        wait = rate_limit_wait(exc.response, attempt)
                        if wait is not None:
                            self.sleep(wait)
                            continue
                    # Missing keys, balances and models are route-specific, so the next fallback may still work.
                    if emitted or last or (status < 500 and status not in {401, 402, 403, 404, 429}):
                        if status == 429:
                            raise ValueError(f"Model {model.selector} is rate-limited (HTTP 429). Free models allow few "
                                             "requests per minute and per day. Wait, configure fallbacks, or add provider "
                                             "credits.") from None
                        raise ValueError(f"Model {model.selector} returned HTTP {status}. Check model access, balance and request support.") from None
                    break
                except httpx.TransportError:
                    if emitted or last:
                        raise
                    break
                except MissingCredential:
                    # A fallback without its key is skipped; the error is reported only if no route is left.
                    if emitted or last:
                        raise
                    break
