"""Show the model the screenshots its tools returned, so it can judge what a page looks like, not only its text."""
import json

from voice_agent.application.artifacts import IMAGE_NAME

MEDIA_TYPES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}
# The newest screenshots of the current request; older ones are already described in the conversation.
MAX_IMAGES = 2
NOTE = ("Screenshots returned by your tools during this request, newest last. Look at them as evidence of what "
        "the page actually shows: overlapping or cut-off elements, wrong colours or contrast, broken layout, "
        "missing images or text that the snapshot does not reveal.")
OMITTED = "[Screenshots were taken, but this model cannot view images. Rely on the text snapshot.]"
ATTACHED = "Images the user attached to this request, in the order given."
ATTACHED_OMITTED = ("[The user attached images, but this model cannot view them. Say so, and ask the user to describe them or to choose a model that can see images.]")


def request_images(history):
    """Image artifacts returned by tool calls since the latest user message, newest last."""
    found = []
    for message in reversed(history):
        if message.get("role") == "user":
            break
        if message.get("role") != "tool":
            continue
        try:
            payload = json.loads(message.get("content") or "")
        except ValueError:
            continue
        artifacts = payload.get("artifacts") if isinstance(payload, dict) else None
        for artifact in reversed(artifacts if isinstance(artifacts, list) else []):
            if isinstance(artifact, dict) and isinstance(artifact.get("name"), str) and IMAGE_NAME.fullmatch(artifact["name"]):
                found.append(artifact)
    return list(reversed(found[:MAX_IMAGES]))


def screenshot_message(history, load):
    """A user message carrying the request's newest screenshots as image parts, or None.

    ``load(artifact_id)`` returns ``(name, base64)`` from the session's artifact store."""
    parts = []
    for artifact in request_images(history):
        try:
            name, encoded = load(artifact["id"])
        except Exception:
            continue
        media = MEDIA_TYPES.get(name.rsplit(".", 1)[-1].lower())
        if media and isinstance(encoded, str):
            parts.append({"type": "image_url", "image_url": {"url": f"data:{media};base64,{encoded}"}})
    if not parts:
        return None
    return {"role": "user", "content": [{"type": "text", "text": NOTE}, *parts]}


def attached_message(state, load):
    """A user message carrying the images attached to the current request, or None."""
    parts = []
    for image in state.get("turn_images") or []:
        try:
            name, encoded = load(image["id"])
        except Exception:
            continue
        media = MEDIA_TYPES.get(name.rsplit(".", 1)[-1].lower())
        if media and isinstance(encoded, str):
            parts.append({"type": "image_url", "image_url": {"url": f"data:{media};base64,{encoded}"}})
    return {"role": "user", "content": [{"type": "text", "text": ATTACHED}, *parts]} if parts else None


def has_images(messages):
    return any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]
                                                          if isinstance(p, dict)) for m in messages)


def without_images(messages):
    """The same messages for a model that cannot view images: image parts become a short text note."""
    plain = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            texts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
            if any(isinstance(p, dict) and p.get("type") == "image_url" for p in content):
                texts = [ATTACHED_OMITTED if texts[:1] == [ATTACHED] else OMITTED]
            message = {**message, "content": "\n".join(t for t in texts if t)}
        plain.append(message)
    return plain
