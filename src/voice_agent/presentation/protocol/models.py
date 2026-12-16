"""The Novex protocol's typed messages: threads, items, request parameters and notifications.

Modelled on the Codex app-server protocol: a *thread* is a Novex session, a *turn* is one request, and an
*item* is one thing that happened in it (a user message, an agent message, a tool call, a context summary).
Messages are JSON-RPC 2.0 objects; the ``"jsonrpc": "2.0"`` member is accepted but not required. The version
is ``MAJOR.MINOR``: a client must send the same MAJOR in ``initialize``; MINOR only adds optional fields,
methods and notifications, so a client ignores anything it does not know.

``novex protocol schema --out DIR`` writes the JSON Schema of every message below."""
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

PROTOCOL_VERSION = "1.1"
SUPPORTED_MAJOR = 1
Key = Annotated[str, Field(min_length=1, max_length=128)]


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class ClientInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(default="", max_length=100)


class InitializeParams(Params):
    protocolVersion: str = Field(pattern=r"^\d+\.\d+$")
    clientInfo: ClientInfo


class ThreadStartParams(Params):
    timezone: str = Field(default="UTC", min_length=1, max_length=128)
    requestKey: Key | None = None


class ThreadListParams(Params):
    archived: bool = False


class ThreadRef(Params):
    threadId: Key


class ThreadSubscribeParams(ThreadRef):
    # Journal sequence already seen; 0 replays the thread's current state first.
    after: int = Field(default=0, ge=0)


class Image(Params):
    mediaType: Literal["image/png", "image/jpeg", "image/webp"]
    data: str = Field(min_length=4, max_length=2 * 1024 * 1024 * 4 // 3 + 4)


class TurnStartParams(ThreadRef):
    text: str = Field(min_length=1, max_length=100000)
    # Since 1.1: up to four pictures sent with the message (base64).
    images: list[Image] | None = Field(default=None, max_length=4)
    # The revision the client last saw; omitted means "the current one".
    revision: int | None = Field(default=None, ge=0)
    requestKey: Key | None = None


class RevisionParams(ThreadRef):
    revision: int = Field(ge=0)
    requestKey: Key | None = None


class ApprovalRespondParams(RevisionParams):
    decision: Literal["approve", "skip", "cancel"]


class ModeSetParams(RevisionParams):
    mode: Literal["manual", "accept-edits", "auto", "plan"]


class UserMessage(BaseModel):
    type: Literal["userMessage"] = "userMessage"
    id: str
    text: str


class AgentMessage(BaseModel):
    type: Literal["agentMessage"] = "agentMessage"
    id: str
    text: str


class ContextSummary(BaseModel):
    type: Literal["contextSummary"] = "contextSummary"
    id: str
    text: str


class ToolCall(BaseModel):
    type: Literal["toolCall"] = "toolCall"
    id: str
    tool: str
    arguments: dict = Field(default_factory=dict)
    # awaitingApproval and approved wait; running is executing; the rest are final (skipped since 1.1).
    status: Literal["awaitingApproval", "approved", "running", "completed", "failed", "denied", "uncertain",
                    "skipped"]
    # How it was approved: a mode name, "rule", "hook", "read" or "person"; None while undecided.
    approval: str | None = None
    # Why a rule or hook asked for review, or why it was denied.
    reason: str | None = None
    # The tool's output as the model saw it, at most 4000 characters.
    result: str | None = None
    # Since 1.1, while waiting: the mode that would approve this kind of call from now on, where it runs
    # (checkout, docker, sandbox, network...) and who proposed it (e.g. "helper 2").
    upgrade: str | None = None
    boundary: str | None = None
    proposedBy: str | None = None


Item = Annotated[Union[UserMessage, AgentMessage, ContextSummary, ToolCall], Field(discriminator="type")]


class Folder(BaseModel):
    kind: str
    path: str


class Usage(BaseModel):
    costUsd: float | None = None
    contextTokens: int | None = None
    contextWindowTokens: int | None = None


class Helper(BaseModel):
    """One delegated helper of the latest delegation."""
    index: int
    role: str | None = None
    objective: str = ""
    status: str
    doingTool: str | None = None
    doingTarget: str | None = None
    error: str | None = None


class CommandResult(BaseModel):
    """What a typed command the service runs itself (/learn, /case, /rate...) reported."""
    command: str | None = None
    summary: str = ""
    lines: list[str] = Field(default_factory=list)


class Thread(BaseModel):
    id: str
    title: str | None = None
    # Novex session status: idle, queued, approved, executing, awaiting_approval, done, failed, uncertain, ...
    status: str
    revision: int
    sequence: int
    mode: str
    message: str | None = None
    items: list[Item] = Field(default_factory=list)
    # Since 1.1.
    folder: Folder | None = None
    usage: Usage | None = None
    helpers: list[Helper] = Field(default_factory=list)
    result: CommandResult | None = None
    budgetPaused: bool = False


class ThreadSummary(BaseModel):
    id: str
    title: str | None = None
    status: str
    revision: int


class InitializeResult(BaseModel):
    protocolVersion: str
    serverInfo: ClientInfo
    capabilities: dict


class ThreadStatus(BaseModel):
    threadId: str
    status: str
    revision: int
    sequence: int
    message: str | None = None
    # Since 1.1: the rest of the thread's state, so a client never needs to re-read it.
    mode: str | None = None
    title: str | None = None
    folder: "Folder | None" = None
    usage: "Usage | None" = None
    helpers: "list[Helper]" = Field(default_factory=list)
    result: "CommandResult | None" = None
    budgetPaused: bool = False


class ItemEvent(BaseModel):
    threadId: str
    item: Item


class ApprovalRequested(BaseModel):
    threadId: str
    revision: int
    item: ToolCall
    # Mode that would approve this kind of call from now on, when one exists.
    upgrade: str | None = None


class ItemDelta(BaseModel):
    """Since 1.1: new text of the model call in flight. kind "text" is the answer, "reasoning" the thinking
    (never sent to read-only connections). The finished text arrives later as an agentMessage item."""
    threadId: str
    itemId: str
    kind: Literal["text", "reasoning"]
    delta: str


class TurnCompleted(BaseModel):
    threadId: str
    status: str
    revision: int


ThreadStatus.model_rebuild()

# Method name -> (params model, result model or a description).
METHODS = {
    "initialize": (InitializeParams, InitializeResult),
    "thread/start": (ThreadStartParams, Thread),
    "thread/list": (ThreadListParams, "list of ThreadSummary"),
    "thread/read": (ThreadRef, Thread),
    "thread/subscribe": (ThreadSubscribeParams, Thread),
    "thread/unsubscribe": (ThreadRef, "{}"),
    "turn/start": (TurnStartParams, Thread),
    "turn/interrupt": (RevisionParams, Thread),
    "approval/respond": (ApprovalRespondParams, Thread),
    "mode/set": (ModeSetParams, Thread),
}
READ_METHODS = {"initialize", "thread/list", "thread/read", "thread/subscribe", "thread/unsubscribe"}
NOTIFICATIONS = {
    "thread/status": ThreadStatus,
    "item/started": ItemEvent,
    "item/completed": ItemEvent,
    "approval/requested": ApprovalRequested,
    "item/delta": ItemDelta,
    "turn/completed": TurnCompleted,
}


def schema():
    """JSON Schema of every method's params and result and every notification, keyed by name."""
    def of(value):
        return value.model_json_schema() if isinstance(value, type) else {"description": value}
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "methods": {name: {"params": of(params), "result": of(result)} for name, (params, result) in METHODS.items()},
        "notifications": {name: of(model) for name, model in NOTIFICATIONS.items()},
        "item": ToolCall.model_json_schema() | {"title": "Item (see each type)"},
        "thread": Thread.model_json_schema(),
    }
