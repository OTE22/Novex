"""Headless, tool-driven agent. Business data belongs to the external tool provider."""
from dataclasses import asdict
from functools import partial
import inspect
import json
import logging
import os
from pathlib import PureWindowsPath
from time import monotonic, time_ns
from threading import Lock
from uuid import uuid4

from voice_agent import DEFAULT_AGENT_NAME

from voice_agent.application.artifacts import extract_artifacts
from voice_agent.application.session_memory import render_session_memory
from voice_agent.application.harness.compaction import (AUTO_COMPACT_AT, DEFAULT_CONTEXT_CHARACTERS, compact_history,
                                                        compaction_span, context_messages, summary_request,
                                                         context_gauge, effective_budget)
from voice_agent.application.harness.live_progress import LiveProgress
from voice_agent.application.usage import budget_stop, record_call
from voice_agent.application.harness.context_manager import build_messages
from voice_agent.application.harness.permission_gate import check_revision
from voice_agent.application.harness.permission_modes import standing_approval, upgrade_mode
from voice_agent.application.harness.tool_executor import repair_arguments, resolve_tool, validate_call
from voice_agent.application.use_cases.start_session import start_session
from voice_agent.application.use_cases.process_turn import process_turn
from voice_agent.application.use_cases.approve_action import decide_action
from voice_agent.application.use_cases.end_session import end_session
from voice_agent.application.use_cases.manage_session import manage_session
from voice_agent.domain.entities.agent_task import DEFAULT_TOOL_STEPS, consume_step
from voice_agent.application.tool_activity import incomplete_answer, repeated_repository_reads, turn_tool_results
from voice_agent.domain.value_objects.tool_call import ToolCall
from voice_agent.domain.value_objects.tool_result import record_result
from voice_agent.application.ports import LanguageModel, ToolRegistry
from voice_agent.application.vision import screenshot_message
from voice_agent.domain import Conflict


def correction(tools, name, exc):
    """Explain a rejected model proposal with the tool's accepted arguments."""
    note = " No call from that response ran. Send corrected calls."
    tool = tools.get(name)
    if tool is None:
        return f"Unknown tool {name}. Available tools: {', '.join(sorted(tools))[:1500]}.{note}"
    schema = tool.schema if isinstance(tool.schema, dict) else {}
    allowed = ", ".join(schema.get("properties") or {}) or "none"
    required = ", ".join(schema.get("required") or []) or "none"
    reason = str(exc) if "arguments" in str(exc) else "Tool arguments must be a JSON object."
    return f"{reason} Allowed arguments: {allowed}. Required: {required}.{note}"


def failure_types(exc):
    """Report nested transport failure classes without logging credentials or content."""
    if isinstance(exc, BaseExceptionGroup):
        return ", ".join(sorted({failure_types(item) for item in exc.exceptions}))
    return type(exc).__name__


EDIT_CHECKPOINTS = {"repo__write", "repo__edit"}


def verify_request(text):
    """Expand /verify into an instruction; other text is returned unchanged.

    /verify runs the configured checks in the sandbox. /verify URL checks a page in the test browser."""
    command, _, target = text.strip().partition(" ")
    if command != "/verify":
        return text
    target = target.strip()
    if not target:
        return ("Verify the shared project: run each configured check with repo__verify, then report which passed, "
                "which failed and why, quoting the relevant output. Do not change any files.")
    return (f"Verify the web page at {target} in the test browser: open it, take an accessibility snapshot and a "
            "screenshot, then read the console messages and the network requests. Report what works, what is broken "
            "(errors, failed requests, missing content) and what you would fix. Do not change any files.")
MAX_CHECKPOINTS = 200
IDLE_STATES = {"ready", "done", "failed", "cancelled", "uncertain"}


class AgentHarness:
    """Coordinates model turns, tool policy, steering, durable approvals and results."""

    def __init__(self, store, registry: ToolRegistry, model: LanguageModel | None = None, skills=None, *, name=DEFAULT_AGENT_NAME,
                 chat_files=None, max_tool_steps=DEFAULT_TOOL_STEPS, context_characters=DEFAULT_CONTEXT_CHARACTERS,
                 budget=None, workspace_folder=None):
        self.store = store
        # Folder each new operator session starts with shared, as the terminal shares its launch folder.
        self.workspace_folder = workspace_folder
        # Where each session's markdown memory file is written at compaction; None keeps it in the journal only.
        self.session_dir = None
        # FileCheckpoints keeping file versions around approved edits for /rewind; None when editing is off.
        self.checkpoints = None
        # Whether tool screenshots are shown to the model: "auto", "on" or "off" (AgentConfig.vision).
        self.vision = "auto"
        # Confirm tools of local MCP servers (servers.*.auto_mode) that auto mode may run without asking.
        self.auto_tools = frozenset()
        # Long-lived local MCP server processes, closed at service shutdown.
        self.mcp_stdio = None
        self.budget = budget or {}
        self.live = LiveProgress()
        self.registry = registry
        self.model = model
        self.skills = skills
        self.exporter = None
        self.channels = None
        self.redis = None
        self.retention_days = None
        self.report_dir = None
        self.name = name
        self.profile = {}
        self.chat_files = chat_files
        self.max_tool_steps = max_tool_steps
        self.context_characters = context_characters

    def _session_registry(self, owner, state):
        bind = getattr(self.registry, "for_session", None)
        registry = bind(owner, state["id"]) if bind else self.registry
        if owner == "local" and self.chat_files and state.get("shared_path"):
            def share(inner):
                return self.chat_files(inner, state["shared_path"])
            # Delegated assistants receive the shared selection's read tools; write tools stay outside their grant.
            return registry.rewrap(share) if hasattr(registry, "rewrap") else share(registry)
        return registry

    def tools(self, owner=None, sid=None):
        registry = self._session_registry(owner, self.get(owner, sid)) if sid else self.registry
        return [asdict(tool) for tool in registry.discover().values()]

    def share_repository(self, owner, sid, value, revision, key):
        """Handle an authenticated operator's explicit file selection as an idempotent session command."""
        if owner != "local" or not self.chat_files:
            raise ValueError("Chat file browsing requires the local operator and an enabled profile.")
        def apply(state):
            check_revision(state, revision)
            if state["status"] not in {"ready", "done", "failed", "cancelled"}:
                raise Conflict("Finish the current turn or cancel its proposal before changing the shared path.")
            if value == "--clear":
                state.pop("shared_path", None)
                # An explicit clear also stops the default workspace folder from coming back.
                state["share_cleared"] = True
            elif value:
                state["shared_path"] = self.chat_files.select(value)
                state.pop("share_cleared", None)
            selection = state.get("shared_path")
            answer = (f"Shared {selection['kind']} for {self._access()}: {selection['name']}."
                      if selection else "No file or folder shared. Use /repo followed by an absolute path.")
            label = selection["name"] if value and selection else value
            state["history"].extend([{"role": "user", "content": ("/repo " + label).rstrip()},
                                     {"role": "assistant", "content": answer}])
            state.pop("fragment", None)
            state.update(status="done", pending=None, message=answer, streamed=False, direct=False, revision=revision + 1)
            return state, "repository_selected"
        return self.store.command(owner, sid, key, ["share_repository", sid, value, revision], apply)

    def _skills_view(self, owner, state):
        """The service's skills, or for a local chat sharing a folder, that project's view of them."""
        selection = state.get("shared_path") if owner == "local" and self.chat_files else None
        if self.skills and selection and selection["kind"] == "folder" and hasattr(self.skills, "for_project"):
            return self.skills.for_project(selection["path"])
        return self.skills

    def list_skills(self, owner=None, sid=None):
        skills = self._skills_view(owner, self.get(owner, sid)) if sid else self.skills
        return skills.names() if skills else []

    def skill_listing(self, owner, sid=None):
        """Each offered skill with its origin (project, home or profile), plus any ignored project settings."""
        skills = self._skills_view(owner, self.get(owner, sid)) if sid else self.skills
        if not skills or not hasattr(skills, "listing"):
            return {"skills": [{"name": name} for name in (skills.names() if skills else [])], "settings_error": None}
        return {"skills": skills.listing(), "settings_error": skills.settings_error}

    def compact(self, owner, sid, revision, key):
        """Compact on request. The summary is written from the snapshot at ``revision`` before the command, so the
        model call never runs inside the store's write transaction; a changed session fails the revision check."""
        note = None
        if not self.store.received(owner, key):
            snapshot = self.get(owner, sid)
            if snapshot["revision"] == revision and snapshot["status"] not in {"queued", "approved", "executing"}:
                note = self._summarize(owner, snapshot, keep_current=False)
        def apply(state):
            check_revision(state, revision)
            if state["status"] in {"queued", "approved", "executing"}:
                raise Conflict("An agent step is running. Retry /compact after it finishes.")
            self._record_summary(state, note)
            if compact_history(state, summary=note and note["summary"]):
                self._estimate_context(state)
            return state, "context_compacted"
        state = self.store.command(owner, sid, key, ["compact", sid, revision], apply)
        self._write_memory(state)
        return state

    def _summarize(self, owner, state, keep_current):
        """Ask the model for a markdown summary of the history a new checkpoint would cover, or None.

        A failure, a missing model or a reached budget falls back to excerpt compaction."""
        span = compaction_span(state, keep_current)
        if self.model is None or span is None or budget_stop(state, self.budget):
            return None
        selector, info = self._model_facts()
        started = monotonic()
        started_ns = time_ns()
        request = summary_request(state, span)
        try:
            reply = self.model.respond(request, {})
        except Exception as exc:
            logging.getLogger(__name__).warning("Compaction summary failed (%s); keeping excerpts.", failure_types(exc))
            if self.exporter:
                self.exporter.model_call(state, started_ns, {"model": selector}, None, request, exc, "compaction")
            return None
        if self.exporter and isinstance(reply, dict):
            self.exporter.model_call(state, started_ns, {"model": reply.get("served_by") or selector}, reply, request,
                                     purpose="compaction")
        text = reply.get("content") if isinstance(reply, dict) else None
        if not isinstance(text, str) or not text.strip():
            return None
        served = reply.get("served_by") if isinstance(reply.get("served_by"), str) else selector
        return {"summary": text, "reply": reply, "model": served,
                "info": info if served == selector else self._model_facts(served)[1],
                "ms": (monotonic() - started) * 1000}

    @staticmethod
    def _record_summary(state, note):
        """Count the summary call's tokens and cost without replacing the call the context gauge reads."""
        if not note:
            return
        last = state.get("last_call")
        record_call(state, note["reply"], note["model"], note["info"], note["ms"])
        if last is None:
            state.pop("last_call", None)
        else:
            state["last_call"] = last

    def _estimate_context(self, state):
        """Re-estimate the context gauge from the compacted history; the provider's count is from before it."""
        window = (self._model_facts()[1] or {}).get("context")
        budget = effective_budget(self.context_characters, window)
        state["context_characters"] = len(json.dumps(context_messages(state, budget), ensure_ascii=False))
        state["context"] = context_gauge(state, budget, window, measured=False)

    def _write_memory(self, state):
        """Mirror a session's memory to sessions/<id>.md. The journal stays the source of truth."""
        if not self.session_dir or not state.get("compaction"):
            return
        try:
            self.session_dir.mkdir(parents=True, exist_ok=True)
            target = self.session_dir / f"{state['id']}.md"
            temporary = target.with_suffix(".md.tmp")
            temporary.write_text(render_session_memory(state), encoding="utf-8")
            os.replace(temporary, target)
        except (OSError, KeyError, TypeError) as exc:
            logging.getLogger(__name__).warning("Session memory file not written (%s).", type(exc).__name__)

    def start(self, owner, timezone_name, key):
        return start_session(self.store, owner, timezone_name, key, self._default_share(owner))

    def _default_share(self, owner):
        """The configured workspace folder for a new operator session, or None when unset or unavailable."""
        if owner != "local" or not self.chat_files or not self.workspace_folder:
            return None
        try:
            return self.chat_files.select(self.workspace_folder)
        except ValueError:
            logging.getLogger(__name__).warning("Default workspace folder is unavailable; new sessions start without one.")
            return None

    def share_request(self, text):
        """The /repo argument a typed message carries, or None for ordinary text.

        A standalone drive-qualified Windows path has the same meaning as /repo PATH."""
        text = text.strip()
        parts = text.split(maxsplit=1)
        if parts[:1] == ["/repo"]:
            return next(iter(parts[1:]), "")
        path = PureWindowsPath(text.strip("\"'"))
        if (self.chat_files and os.name == "nt" and text.isprintable()
                and path.is_absolute() and len(path.drive) == 2):
            return text
        return None

    def submit(self, owner, sid, text, revision, key, remote=False):
        """Route typed text from any presentation adapter: /repo selections, else an ordinary turn.

        A typed request in an operator session without a grant (one created before workspace_folder was set,
        and not cleared with /repo --clear) adopts the default folder. Speech and webhook turns never do."""
        value = self.share_request(text)
        if value is not None:
            return self.share_repository(owner, sid, value, revision, key)
        text = verify_request(text)
        selection = self._default_share(owner)
        adopt = (selection, f"Shared {selection['kind']} for {self._access()}: {selection['name']}.") if selection else None
        return process_turn(self.store, owner, sid, text, revision, key, adopt, remote)

    def end(self, owner, sid, revision, key):
        return end_session(self.store, owner, sid, revision, key)

    def get(self, owner, sid):
        return self.store.get(owner, sid)

    def sessions(self, owner, archived=False):
        return [s for s in self.store.sessions(owner) if bool(s.get("archived")) == archived]

    def manage(self, owner, sid, action, value, revision, key):
        result = manage_session(self.store, owner, sid, action, value, revision, key)
        if action == "delete":
            self.forget_memory([sid])
        return result

    def forget_memory(self, ids):
        """Remove the memory files of deleted or expired sessions."""
        for sid in ids:
            if self.session_dir and isinstance(sid, str) and sid.replace("-", "").isalnum():
                try:
                    (self.session_dir / f"{sid}.md").unlink(missing_ok=True)
                except OSError:
                    logging.getLogger(__name__).warning("Session memory file not removed.")
                if self.checkpoints:
                    self.checkpoints.forget(sid)

    def _before_edit(self, owner, state, call):
        """Keep the file's current version before an approved repo__write or repo__edit runs."""
        if (not self.checkpoints or owner != "local" or call["tool"] not in EDIT_CHECKPOINTS
                or not state.get("shared_path")):
            return None
        try:
            target = self.chat_files(None, state["shared_path"])._target(call["arguments"]["path"])
            return target, self.checkpoints.capture(state["id"], target)
        except (ValueError, OSError, KeyError):
            # The edit tool refuses the same path itself; an unreadable file simply has no checkpoint.
            logging.getLogger(__name__).warning("No checkpoint for this edit.")
            return None

    def _after_edit(self, state, call, before, result):
        if not before or not isinstance(result, dict) or "error" in result:
            return
        target, digest = before
        try:
            after = self.checkpoints.capture(state["id"], target)
        except (ValueError, OSError):
            return
        users = [m for m in state["history"] if m["role"] == "user"]
        entry = {"turn": len(users), "prompt": str(users[-1]["content"])[:120] if users else "", "call": call["id"],
                 "path": call["arguments"]["path"], "target": str(target), "before": digest, "after": after}
        state["checkpoints"] = [*state.get("checkpoints", []), entry][-MAX_CHECKPOINTS:]

    def checkpoint_turns(self, owner, sid):
        """The requests whose file edits can be rewound, newest last."""
        turns = {}
        for entry in self.get(owner, sid).get("checkpoints", []):
            row = turns.setdefault(entry["turn"], {"turn": entry["turn"], "prompt": entry["prompt"], "files": []})
            if entry["path"] not in {f["path"] for f in row["files"]}:
                row["files"].append({"path": entry["path"], "change": "created" if entry["before"] is None else "modified"})
        return [turns[turn] for turn in sorted(turns)]

    def rewind(self, owner, sid, turn, revision, key):
        """Restore files edited from request ``turn`` onwards, if nobody changed them since; a revision-bound command.

        The files are restored before the command commits and only when the command ID is new, so a retry
        never writes twice. A file changed by someone else since Novex's edit stops the whole rewind."""
        if not self.checkpoints or owner != "local":
            raise ValueError("File checkpoints need chat_file_editing on the local operator's sessions.")
        if not self.store.received(owner, key):
            snapshot = self.get(owner, sid)
            check_revision(snapshot, revision)
            if snapshot["status"] not in IDLE_STATES:
                raise Conflict("Wait for the current task to finish, or stop it, before rewinding.")
            plan = {}
            for entry in snapshot.get("checkpoints", []):
                if entry["turn"] >= turn:
                    plan.setdefault(entry["target"], [entry["before"], entry["after"], entry["path"]])[1] = entry["after"]
            if not plan:
                raise ValueError(f"No file edits to rewind from request {turn}.")
            changed = [path for target, (before, after, path) in plan.items()
                       if self.checkpoints.digest(target) not in {before, after}]
            if changed:
                raise Conflict("Rewind refused; nothing changed. These files were changed after Novex edited them: "
                               + ", ".join(changed) + ".")
            for target, (before, _, _) in plan.items():
                self.checkpoints.restore(sid, target, before)

        def apply(state):
            check_revision(state, revision)
            restored = sorted({e["path"] for e in state.get("checkpoints", []) if e["turn"] >= turn})
            state["checkpoints"] = [e for e in state.get("checkpoints", []) if e["turn"] < turn]
            state["history"].append({"role": "assistant", "content":
                f"Rewound {len(restored)} file(s) to how they were before request {turn}: {', '.join(restored)}."})
            state["revision"] += 1
            return state, "files_rewound"
        return self.store.command(owner, sid, key, ["rewind", sid, turn, revision], apply)

    def memory(self, owner, sid):
        """What the model is carrying for a session: its summary, project instruction files and saved preferences."""
        state = self.get(owner, sid)
        read = getattr(self.chat_files, "instructions", None)
        selection = state.get("shared_path") if owner == "local" else None
        compaction = state.get("compaction") or {}
        return {"markdown": render_session_memory(state), "summary": compaction.get("summary"),
                "compactions": compaction.get("count", 0), "through": compaction.get("through", 0),
                "instructions": [name for name, _ in (read(selection) if read and selection else [])],
                "preferences": self.store.notes(owner),
                "file": str(self.session_dir / f"{sid}.md") if self.session_dir and compaction else None}

    def events(self, owner, sid, after):
        return self.store.events(owner, sid, after)

    def _access(self):
        return ("reading, plus approved edits and commands" if getattr(self.chat_files, "editing", False)
                else "read-only browsing")

    def turn(self, owner, sid, text, revision, key, remote=False):
        return process_turn(self.store, owner, sid, text, revision, key, remote=remote)

    def decide(self, owner, sid, action, revision, key):
        return decide_action(self.store, owner, sid, action, revision, key)

    def _plan(self, owner, state, tools):
        continuation = None
        if state.get("tool_batch"):
            proposal = state["tool_batch"]["remaining"].pop(0)
            resolve_tool(tools, proposal)
        elif state["direct"]:
            parts = state["history"][-1]["content"].split(maxsplit=2)
            if len(parts) < 2:
                raise ValueError("Use /tool NAME followed by a JSON object.")
            proposal = self._propose(tools, parts[1], json.loads(parts[2]) if len(parts) == 3 else {})
        else:
            if self.model is None:
                raise ValueError("Configure a language model or invoke an external tool using /tool NAME {}.")
            selector, info = self._model_facts()
            window = (info or {}).get("context")
            budget = effective_budget(self.context_characters, window)
            if not state.get("finalize_reason") and context_gauge(state, budget, window)["used"] >= AUTO_COMPACT_AT:
                # Earlier exchanges become a model-written summary before this call; the request in progress stays whole.
                note = self._summarize(owner, state, keep_current=True)
                self._record_summary(state, note)
                if compact_history(state, keep_current=True, summary=note and note["summary"]):
                    state["compaction"]["auto"] = True
                    self._write_memory(state)
            if reason := budget_stop(state, self.budget):
                state.pop("finalize_reason", None)
                state.pop("tool_batch", None)
                answer = (f"Paused: {reason}. Nothing else was sent to the model. Type /budget raise to allow "
                          "another budget's worth of use, then ask me to continue.")
                state["history"].append({"role": "assistant", "content": answer})
                state.update(status="done", message=answer, budget_paused=True)
                return "budget_reached", None
            messages = build_messages(state, owner, self.store, self._skills_view(owner, state), self.name, budget)
            if self.chat_files and owner == "local":
                selection = state.get("shared_path")
                if selection and getattr(self.chat_files, "editing", False):
                    messages[0]["content"] += (f"\nThe user shared a {selection['kind']} on their computer. "
                        "Use the repo tools with relative paths, starting at '.'. Read files before changing them. "
                        "repo__write, repo__edit and repo__shell change the user's real files. Depending on the "
                        f"permission mode ({state.get('approval_mode', 'manual')}) the user may review each one, "
                        "so propose focused changes and verify them. Worker tools use a separate sandbox.")
                elif selection:
                    messages[0]["content"] += (f"\nThe user shared a {selection['kind']} for reading. "
                        "Use the available repo tools with relative paths, starting at '.'. Worker tools use a separate sandbox.")
                read = getattr(self.chat_files, "instructions", None)
                for name, text in (read(selection) if read and selection else []):
                    # Re-read before every call, so project rules survive compaction.
                    messages[0]["content"] += (f"\n\nProject instructions from {name} in the shared folder. Follow "
                        f"them for work in this project unless the user says otherwise:\n{text}")
                else:
                    messages[0]["content"] += "\nFor code on the user's computer, ask them to type /repo followed by an absolute file or folder path."
            finalizing = state.get("finalize_reason")
            if state["steps"] >= self.max_tool_steps:
                finalizing = f"This turn reached the configured limit of {self.max_tool_steps} tool calls."
            if finalizing:
                tools = {}
                messages.append({"role": "user", "content": f"{finalizing} Give your final answer now using the "
                                 "observed results. Explain what is still unknown. Do not request more tools."})
            state.pop("fragment", None)
            state["streamed"] = False

            def emit(text):
                frame = {**state, "fragment": text, "streamed": True}
                if not self.store.advance(owner, frame, state["sequence"], "speech_segment"):
                    raise Conflict("Response superseded.")
                state.update(sequence=frame["sequence"], streamed=True)

            state["context_characters"] = len(json.dumps(messages, ensure_ascii=False))
            if self.vision != "off":
                # Screenshots ride along with this call only; they are not counted in the context gauge or kept.
                shown = screenshot_message(state["history"], partial(self.store.artifact, owner, state["id"]))
                if shown:
                    messages.insert(len(messages) - 1 if finalizing else len(messages), shown)
            progress = {"on_progress": lambda event: self.live.feed(owner, state["id"], event)} if self.streams_progress else {}
            self.live.start(owner, state["id"], state["steps"])
            started = monotonic()
            started_ns = time_ns()
            try:
                if hasattr(type(self.model), "respond_to_session"):
                    reply = self.model.respond_to_session(messages, tools, emit, self.store, owner, state["id"], **progress)
                else:
                    reply = self.model.respond(messages, tools, emit, **progress)
            except Exception as exc:
                if self.exporter and not isinstance(exc, Conflict):
                    self.exporter.model_call(state, started_ns, {"model": selector}, None, messages, exc)
                raise
            finally:
                self.live.finish(owner, state["id"])
            served = reply.get("served_by") if isinstance(reply.get("served_by"), str) else selector
            served_info = info if served == selector else self._model_facts(served)[1]
            thinking_ms = self.live.get(owner, state["id"]).get("thinking_ms", 0)
            call = record_call(state, reply, served, served_info, (monotonic() - started) * 1000, thinking_ms)
            if self.exporter:
                self.exporter.model_call(state, started_ns, call, reply, messages)
            window = (served_info or {}).get("context") or window
            state["context"] = context_gauge(state, effective_budget(self.context_characters, window), window)
            state.pop("budget_paused", None)
            calls = reply.get("tool_calls") or []
            answer = reply.get("content")
            if finalizing or (not calls and isinstance(answer, str) and answer.strip()):
                if calls or not isinstance(answer, str) or not answer.strip():
                    if not calls and not state.get("finalize_reason"):
                        return self._request_final(state, finalizing)
                    answer = incomplete_answer(finalizing, turn_tool_results(state["history"]))
                state.pop("finalize_reason", None)
                state["history"].append({"role": "assistant", "content": answer})
                state.update(status="done", message=answer)
                return "answered", None
            if not calls:
                return self._request_final(state, "The provider returned no answer text.")
            if len(calls) > self.max_tool_steps - state["steps"]:
                return self._request_final(state, "The proposed batch exceeds the remaining tool allowance.")
            proposals, rejected = [], []
            for c in calls:
                name, raw = c["function"]["name"], c["function"].get("arguments") or "{}"
                try:
                    proposals.append(self._propose(tools, name, json.loads(raw)))
                except ValueError as exc:
                    rejected.append((name, raw, correction(tools, name, exc)))
            if rejected:
                # Like a malformed result, an invalid proposal goes back to the model so it can correct the call.
                for name, raw, error in rejected:
                    try:
                        arguments = json.loads(raw)
                    except ValueError:
                        arguments = None
                    if not isinstance(arguments, dict):
                        arguments = {"unparsed": str(raw)[:500]}
                    if self.exporter:
                        self.exporter.rejected_tool(state, name, arguments, error)
                    record_result(state, {"tool": name, "arguments": arguments, "id": uuid4().hex}, {"error": error})
                consume_step(state, self.max_tool_steps)
                state.update(status="queued", message="Asked the model to correct an invalid tool call.")
                return "tool_rejected", None
            if (owner == "local" and self.chat_files and state.get("shared_path") and state["steps"] >= 2
                    and repeated_repository_reads(proposals, turn_tool_results(state["history"]))):
                return self._request_final(state, "The same repository reads have already returned identical results twice.")
            continuation = reply.get("_novex_continuation")
            proposal = proposals[0]
            if len(proposals) > 1:
                state["tool_batch"] = {"remaining": proposals[1:], "history_index": len(state["history"])}
        consume_step(state, self.max_tool_steps)
        # The policy stays "confirm" when a mode grants the call, so recovery and failure handling still
        # treat its outcome as an external effect.
        granted = standing_approval(state, proposal, self.auto_tools)
        if granted and granted != "read":
            proposal["approval"] = granted
        elif not granted and (upgrade := upgrade_mode(state, proposal, self.auto_tools)):
            # A display hint for clients offering "allow and stop asking"; approval still needs a person.
            proposal["upgrade"] = upgrade
        state["pending"] = proposal
        state["status"] = "approved" if granted else "awaiting_approval"
        state["message"] = ("Reading from external tool." if granted == "read" else
                            f"Approved by {granted} mode." if granted else "Review tool and arguments.")
        return "tool_requested", continuation

    def _model_facts(self, selector=None):
        """The selector and cached catalog facts of the model that will answer, when the adapter exposes them."""
        if selector is None and hasattr(self.model, "settings"):
            try:
                selector = self.model.settings().get("model")
            except Exception:
                selector = None
        if not isinstance(selector, str):
            selector = None
        info = None
        if selector and hasattr(self.model, "info"):
            try:
                info = self.model.info(selector)
            except Exception:
                info = None
        return selector, info if isinstance(info, dict) else None

    @property
    def streams_progress(self):
        """Adapters that accept on_progress report thinking and output sizes while they stream."""
        method = getattr(type(self.model), "respond_to_session", None) or getattr(type(self.model), "respond", None)
        try:
            return method is not None and "on_progress" in inspect.signature(method).parameters
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _request_final(state, reason):
        state.update(finalize_reason=reason, message="Preparing an answer from the available results.", status="queued")
        return "finalizing", None

    @staticmethod
    def _propose(tools, name, arguments):
        tool = tools.get(name)
        if not tool:
            raise ValueError(f"Tool is unavailable or unauthorized: {name}")
        arguments = repair_arguments(tool, arguments)
        validate_call(tool, arguments)
        return ToolCall.propose(tool, arguments)

    def dispatch_one(self, job=None):
        if job is None:
            job = self.store.next_job()
            if not job:
                return False
            owner, state = job
        else:
            owner, snapshot = job
            state = self.get(owner, snapshot["id"])
            if state["sequence"] != snapshot["sequence"]:
                return False
        if state["status"] not in {"queued", "approved"}:
            return False
        expected = state["sequence"]
        artifacts = []
        attempted = False
        span = result = None
        continuation = None
        started = monotonic()
        try:
            registry = self._session_registry(owner, state)
            known = state.get("pending") or next(iter(state.get("tool_batch", {}).get("remaining", [])), None)
            if state.get("finalize_reason") or (not known and state["steps"] >= self.max_tool_steps):
                tools = {}
            elif known and hasattr(registry, "discover_call"):
                tools = registry.discover_call(known["tool"])
            else:
                tools = registry.discover()
            # Plan mode researches with read tools only; nothing that changes state is offered or dispatched.
            if state.get("read_only") or state.get("plan_mode"):
                tools = {name: tool for name, tool in tools.items() if tool.policy == "read"}
            if state["status"] == "queued":
                try:
                    kind, continuation = self._plan(owner, state, tools)
                finally:
                    expected = state["sequence"]
            else:
                call = state["pending"]
                tool = resolve_tool(tools, call)
                state.update(status="executing", message="External tool in progress.")
                if not self.store.advance(owner, state, expected, "tool_started"):
                    return True
                expected = state["sequence"]
                if self.exporter:
                    span = self.exporter.submit(state, "tool_started")
                attempted = True
                checkpoint = self._before_edit(owner, state, call)
                if hasattr(registry, "invoke_with_progress"):
                    reporting = Lock()
                    def progress(child, phase):
                        nonlocal expected
                        with reporting:
                            state.setdefault("children", {})[f"{call['id']}/{child}"] = phase
                            if not self.store.advance(owner, state, expected, "subagent_" + phase):
                                raise Conflict("Delegation superseded.")
                            expected = state["sequence"]
                    if span and hasattr(registry, "invoke_observed"):
                        observe_child = partial(self.exporter.observe_child, span)
                        observe_model = partial(self.exporter.observe_child_model, span)
                        result = registry.invoke_observed(tool, call["arguments"], progress, observe_child,
                                                          observe_model=observe_model)
                    else:
                        result = registry.invoke_with_progress(tool, call["arguments"], progress)
                else:
                    result = registry.invoke(tool, call["arguments"])
                self._after_edit(state, call, checkpoint, result)
                result, artifacts = extract_artifacts(result, call["id"])
                if artifacts:
                    state.setdefault("artifacts", []).extend(result["artifacts"])
                content = record_result(state, call, result)
                if not state.get("tool_batch", {}).get("remaining"):
                    state.pop("tool_batch", None)
                state.update(status="done" if state["direct"] else "queued", pending=None, message=content)
                kind = "tool_completed"
        except Exception as exc:
            # Connector failures may contain credentials or personal data in their URL/body.
            logging.getLogger(__name__).warning("Agent step failed (%s)", failure_types(exc))
            state.pop("tool_batch", None)
            uncertain = attempted and call["policy"] == "confirm"
            message = "External outcome is uncertain. Check the provider before repeating this action." if uncertain else (
                str(exc) if isinstance(exc, ValueError) and not attempted else "External provider failed. Check its connection and configuration.")
            state.update(status="uncertain" if uncertain else "failed", message=message)
            kind = state["status"]
        if span:
            self.exporter.finish_tool(span, result, state["status"])
        state["last_step_ms"] = round((monotonic() - started) * 1000, 1)
        if self.store.advance(owner, state, expected, kind, artifacts, continuation=continuation) and self.exporter:
            self.exporter.submit(state, kind)
        return True
