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
from voice_agent.application.harness import cases, learning
from voice_agent.application.helper_tasks import record_finding, track_helper
from voice_agent.application.harness.subagent_manager import default_check, verify_checks
from voice_agent.application.usage import budget_stop, record_call
from voice_agent.application.harness.context_manager import build_messages
from voice_agent.application.harness.knowledge import INSPECT, bounded_result, inspect_knowledge, knowledge_request
from voice_agent.application.harness.retrieval import (SEARCH, add_guidance, matching_tools, objective,
                                                       remember_read, schema_size, shortlist, wiki_request)
from voice_agent.application.harness.permission_gate import check_revision
from voice_agent.application.harness.hooks import HookBus, Verdict
from voice_agent.application.harness.permission_rules import PermissionRules, review
from voice_agent.application.tracing import NoTracer
from voice_agent.application.harness.permission_modes import upgrade_mode
from voice_agent.application.harness.tool_executor import correction, repair_arguments, resolve_tool, validate_call
from voice_agent.application.use_cases.start_session import start_session
from voice_agent.application.use_cases.process_turn import process_turn
from voice_agent.application.use_cases.approve_action import decide_action
from voice_agent.application.use_cases.end_session import end_session
from voice_agent.application.use_cases.manage_session import manage_session
from voice_agent.domain.entities.agent_task import DEFAULT_TOOL_STEPS, consume_step
from voice_agent.application.tool_activity import (incomplete_answer, repeated_repository_reads, turn_tool_results,
                                                   untested_changes)
from voice_agent.domain.value_objects.tool_call import ToolCall
from voice_agent.domain.value_objects.tool_result import record_result
from voice_agent.application.ports import LanguageModel, ToolRegistry
from voice_agent.application.vision import attached_message, screenshot_message
from voice_agent.domain import Conflict


def failure_types(exc):
    """Report nested transport failure classes without logging credentials or content."""
    if isinstance(exc, BaseExceptionGroup):
        return ", ".join(sorted({failure_types(item) for item in exc.exceptions}))
    return type(exc).__name__


WIKI_WRITES = {"wiki__propose", "wiki__promote"}
TURN_ENDS = {"done", "failed", "uncertain", "cancelled"}
EDIT_CHECKPOINTS = {"repo__write", "repo__edit"} | WIKI_WRITES


TEST_CHANGES = (
    "\nTest what you change. After editing files, and before your final answer, check the change with "
    "repo__verify: first the tests closest to the change (pass a command that runs only the affected test file "
    "or test), then the full configured check. If no test covers the changed code and the project already has "
    "tests nearby, add one in the same style; do not add tests to a project that has none. If a check fails, "
    "fix the cause and check again. Report what passed, what failed and anything you could not check.")
CHANGE_CHECK = "final check of this turn's changes"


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
IDLE_STATES = {"ready", "done", "failed", "cancelled"}


class AgentHarness:
    """Coordinate model turns, tool policy, steering and revision-bound reviews of actions and lessons."""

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
        self.tool_limit = 24
        self.knowledge = None
        self.learning_test = None
        # Integrations the composition root (bootstrap) attaches; None or the default when absent.
        self.worker_slots = 4  # concurrent dispatch slots of the local worker
        self.agent_config = None  # the validated AgentConfig this harness was built from
        self.release = {}  # release_versions(config): code, prompt and tool versions recorded with traces
        self.scheduler = None  # Scheduler running the profile's scheduled prompts
        self.mcp_setup = None  # MCPSetup: add, test and remove MCP servers from the service
        self.case_runner = None  # CaseRunner replaying the operator's saved test cases
        self.push_folder = None  # folder of the Web Push signing key; None turns phone notifications off
        self.push_delay = 20  # seconds an approval waits before phones are woken
        self.hooks = HookBus()  # lifecycle hooks: tool.before/after, turn, session, compaction, helpers
        self.permissions = PermissionRules()  # deny, ask and allow rules evaluated around the permission mode
        self.tracer = NoTracer()  # OpenTelemetry GenAI spans for turns, model calls and tool runs
        self.project_settings = None  # folder -> a trusted project's .novex/settings.json, or None
        self.disabled_modes = frozenset()  # permission modes nobody may use (managed settings)
        self._learning_lock = Lock()
        self._sealed = True

    def __setattr__(self, name, value):
        # Every dependency is declared above, so a misspelled or undeclared integration fails at startup.
        if getattr(self, "_sealed", False) and name not in self.__dict__ and not hasattr(type(self), name):
            raise AttributeError(f"AgentHarness has no dependency named {name!r}; declare it in __init__.")
        object.__setattr__(self, name, value)

    def _session_registry(self, owner, state):
        bind = getattr(self.registry, "for_session", None)
        registry = bind(owner, state["id"]) if bind else self.registry
        if owner == "local" and self.chat_files and state.get("shared_path"):
            def share(inner):
                files = self.chat_files(inner, state["shared_path"])
                # No compiler schemas in a model-less checkout. Direct operator commands still work.
                if (self.knowledge and files.is_folder and not state.get("remote_turn")
                        and (state.get("direct") or getattr(self.model, "providers", ()))):
                    files.tools.update(self.knowledge.tools(state))
                if (state.get("pending") or {}).get("tool") in WIKI_WRITES:
                    files.reviewed_sources = state["pending"].get("evidence")
                return files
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
            previous = state.get("shared_path")
            if value == "--clear":
                state.pop("shared_path", None)
                # An explicit clear also stops the default workspace folder from coming back.
                state["share_cleared"] = True
            elif value:
                state["shared_path"] = self.chat_files.select(value)
                state.pop("share_cleared", None)
            selection = state.get("shared_path")
            state.pop("learning_result", None)
            state["learning_detached"] = True
            if previous and selection != previous:
                for field in ("compiled_selection", "question_pointer", "knowledge_refs", "wiki_matches", "discovered_tools", "retrieval", "compaction",
                              "last_verification", "verified_this_turn"):
                    state.pop(field, None)
                state["context_start"] = len(state["history"])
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
        if self.hooks:
            self.hooks.emit("compaction.before", self.hook_payload(state, automatic=keep_current))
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

    def _record_helper_call(self, state, detail):
        """Count a delegated assistant's model call in the session's usage and budgets, like a compaction call,
        without replacing the call the context gauge reads."""
        selector, info = self._model_facts()
        served = detail.get("served_by") if isinstance(detail.get("served_by"), str) else selector
        self._record_summary(state, {"reply": {"usage": detail["usage"]}, "model": served,
                                     "info": info if served == selector else self._model_facts(served)[1], "ms": 0})
        state["usage"]["helper_calls"] = state["usage"].get("helper_calls", 0) + 1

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

    def start(self, owner, timezone_name, key, *, remote=False):
        fresh = bool(self.hooks) and not self.store.received(owner, key)
        state = start_session(self.store, owner, timezone_name, key, None if remote else self._default_share(owner))
        if fresh:
            self.hooks.emit("session.start", self.hook_payload(state))
        return state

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

    def submit(self, owner, sid, text, revision, key, remote=False, *, linked_sender=False, account_rating=False,
               images=None):
        """Accept one typed message (see _submit); a newly queued model turn fires the turn.start hooks once."""
        fresh = bool(self.hooks) and not self.store.received(owner, key)
        state = self._submit(owner, sid, text, revision, key, remote, linked_sender=linked_sender,
                             account_rating=account_rating, images=images)
        if fresh and isinstance(state, dict) and state.get("status") == "queued" and "history" in state:
            self.hooks.emit("turn.start", self.hook_payload(state, text_characters=len(text)))
        return state

    def _submit(self, owner, sid, text, revision, key, remote=False, *, linked_sender=False, account_rating=False,
                images=None):
        """Route typed commands for learning and checkout selection separately from model turns.

        A typed request in an operator session without a grant (one created before workspace_folder was set,
        and not cleared with /repo --clear) adopts the default folder. Speech and webhook turns never do."""
        parts = text.split(maxsplit=1)
        if images and (text.startswith("/") or self.share_request(text) is not None):
            raise ValueError("Attach images to a message, not to a command.")
        if parts and parts[0] == cases.COMMAND:
            return cases.execute(self, owner, sid, text, revision, key, remote)
        if parts and parts[0] in learning.COMMANDS:
            if parts[0] == "/learn" and len(parts) > 1 and parts[1].startswith("test "):
                with self._learning_lock:
                    return learning.execute(self, owner, sid, text, revision, key, remote)
            return learning.execute(self, owner, sid, text, revision, key, remote, account_rating=account_rating)
        value = self.share_request(text)
        if value is not None:
            # Only a typed command from a configured, authenticated messaging sender can
            # explicitly share a path remotely. Voice transcripts always enter through turn().
            if remote and not (linked_sender and text.strip().split(maxsplit=1)[0] == "/repo"):
                raise Conflict("Select a checkout from a local Novex client or type /repo in your linked chat.")
            return self.share_repository(owner, sid, value, revision, key)
        text = knowledge_request(wiki_request(verify_request(text)))
        selection = None if remote else self._default_share(owner)
        adopt = (selection, f"Shared {selection['kind']} for {self._access()}: {selection['name']}.") if selection else None
        return process_turn(self.store, owner, sid, text, revision, key, adopt, remote, images)

    def end(self, owner, sid, revision, key):
        fresh = bool(self.hooks) and not self.store.received(owner, key)
        state = end_session(self.store, owner, sid, revision, key)
        if fresh and isinstance(state, dict) and "id" in state:
            self.hooks.emit("session.end", self.hook_payload(state))
        return state

    def get(self, owner, sid):
        return self.store.get(owner, sid)

    def sessions(self, owner, archived=False):
        return [s for s in self.store.sessions(owner) if bool(s.get("archived")) == archived]

    def manage(self, owner, sid, action, value, revision, key):
        if action == "mode" and value in self.disabled_modes:
            raise ValueError(f"The {value} permission mode is turned off in this Novex's settings.")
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
            files = self.chat_files(None, state["shared_path"])
            if call["tool"] in WIKI_WRITES:
                target = files.wiki.destination(call["arguments"], call["tool"] == "wiki__promote")
                if target.is_relative_to(files.wiki.home):
                    path = "Novex home/" + target.relative_to(files.wiki.home).as_posix()
                else:
                    path = target.relative_to(files.root).as_posix()
            else:
                path = call["arguments"]["path"]
                target = files._target(path)
            return target, self.checkpoints.capture(state["id"], target), path
        except (ValueError, OSError, KeyError):
            # The edit tool refuses the same path itself; an unreadable file simply has no checkpoint.
            logging.getLogger(__name__).warning("No checkpoint for this edit.")
            return None

    def _after_edit(self, state, call, before, result):
        if not before or not isinstance(result, dict) or "error" in result:
            return
        target, digest, path = before
        try:
            after = self.checkpoints.capture(state["id"], target)
        except (ValueError, OSError):
            return
        users = [m for m in state["history"] if m["role"] == "user"]
        entry = {"turn": len(users), "prompt": str(users[-1]["content"])[:120] if users else "", "call": call["id"],
                 "path": path, "target": str(target), "before": digest, "after": after}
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

    def _plan(self, owner, state, tools, lease=None):
        continuation = None
        if state.get("tool_batch"):
            proposal = state["tool_batch"]["remaining"].pop(0)
            resolve_tool(tools, proposal)
        elif state["direct"]:
            parts = state["history"][-1]["content"].split(maxsplit=2)
            if len(parts) < 2:
                raise ValueError("Use /tool NAME followed by a JSON object.")
            if parts[1] == SEARCH.name and SEARCH.name not in tools:
                tools = {**tools, SEARCH.name: SEARCH}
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
            count, every = len(tools), tools
            tools = shortlist(tools, objective(state), state.get("discovered_tools", ()), self.tool_limit)
            schema_chars = schema_size(tools)
            messages = build_messages(state, owner, self.store, self._skills_view(owner, state), self.name,
                                      max(budget // 3, budget - schema_chars))
            wiki = None
            if self.chat_files and owner == "local":
                selection = state.get("shared_path")
                if selection and any(t.identity.startswith("wiki-v2:") for t in tools.values()):
                    wiki = self.chat_files(None, selection).wiki
                if selection and getattr(self.chat_files, "editing", False):
                    messages[0]["content"] += (f"\nThe user shared a {selection['kind']} on their computer. "
                        "Use the repo tools with relative paths, starting at '.'. Read files before changing them. "
                        "repo__write, repo__edit and repo__shell change the user's real files. Depending on the "
                        f"permission mode ({state.get('approval_mode', 'manual')}) the user may review each one, "
                        "so propose focused changes and verify them. Worker tools use a separate sandbox.")
                    if self._tests_changes(every):
                        messages[0]["content"] += TEST_CHANGES
                elif selection:
                    messages[0]["content"] += (f"\nThe user shared a {selection['kind']} for reading. "
                        "Use the available repo tools with relative paths, starting at '.'. Worker tools use a separate sandbox.")
                else:
                    messages[0]["content"] += "\nFor code on the user's computer, ask them to type /repo followed by an absolute file or folder path."
                read = getattr(self.chat_files, "instructions", None)
                for name, text in (read(selection) if read and selection else []):
                    # Re-read before every call, so project rules survive compaction.
                    messages[0]["content"] += (f"\n\nProject instructions from {name} in the shared folder. Follow "
                        f"them for work in this project unless the user says otherwise:\n{text}")
            add_guidance(state, messages, tools, wiki)
            messages[0]["content"] += learning.guidance(self.store, owner, state)
            if (self.knowledge and owner == "local" and not state.get("remote_turn")
                    and (state.get("shared_path") or {}).get("kind") == "folder"):
                try:
                    self.knowledge.guide(state, messages, objective(state), budget // 5)
                except (ValueError, OSError, KeyError, IndexError):
                    state["retrieval"]["compiled_error"] = 1
            if "delegate_research" in tools and "repo__edit" in tools:
                messages[0]["content"] += (
                    "\nFor delegated changes, use one delegate_research call with an object per helper. "
                    "Give each helper its own paths array and explicitly ask it to call propose_edit or "
                    "propose_create. Without paths a helper cannot submit a fix. For research, comparisons "
                    "or explanations, omit paths entirely and keep the task read-only.")
            if "browser__browser_take_screenshot" in tools:
                messages[0]["content"] += (
                    "\nWhen testing a web page end to end, take a screenshot of the resulting page as evidence "
                    "before your verdict. Use browser__browser_take_screenshot without a filename to view it.")
            finalizing = state.get("finalize_reason")
            if state["steps"] >= self.max_tool_steps:
                finalizing = f"This turn reached the configured limit of {self.max_tool_steps} tool calls."
            if finalizing:
                tools = {}
                schema_chars = 0
                messages.append({"role": "user", "content": f"{finalizing} Give your final answer now using the "
                                 "observed results. Explain what is still unknown. Do not request more tools."})
            state.pop("fragment", None)
            state["streamed"] = False

            def emit(text):
                frame = {**state, "fragment": text, "streamed": True}
                if not self.store.advance(owner, frame, state["sequence"], "speech_segment", lease=lease):
                    raise Conflict("Response superseded.")
                state.update(sequence=frame["sequence"], streamed=True)

            message_chars = len(json.dumps(messages, ensure_ascii=False))
            state["context_characters"] = message_chars + schema_chars
            state["retrieval"].update(message_characters=message_chars, schema_characters=schema_chars,
                                      tools_available=count, tools_sent=len(tools),
                                      tool_result_characters=sum(len(m["content"]) for m in messages if m["role"] == "tool"))
            if self.vision != "off":
                # Screenshots ride along with this call only; they are not counted in the context gauge or kept.
                load = partial(self.store.artifact, owner, state["id"])
                for shown in (attached_message(state, load), screenshot_message(state["history"], load)):
                    if shown:
                        messages.insert(len(messages) - 1 if finalizing else len(messages), shown)
            progress = {"on_progress": lambda event: self.live.feed(owner, state["id"], event)} if self.streams_progress else {}
            self.live.start(owner, state["id"], state["steps"])
            started = monotonic()
            started_ns = time_ns()
            try:
                if hasattr(type(self.model), "respond_to_session"):
                    routed = {"routing": state["routing"]} if state.get("routing") else {}
                    reply = self.model.respond_to_session(messages, tools, emit, self.store, owner, state["id"],
                                                          **progress, **routed)
                else:
                    reply = self.model.respond(messages, tools, emit, **progress)
            except Exception as exc:
                if self.exporter and not isinstance(exc, Conflict):
                    self.exporter.model_call(state, started_ns, {"model": selector}, None, messages, exc)
                self.tracer.record("chat", selector or "", started_ns, error=exc,
                                   **{"gen_ai.request.model": selector, "gen_ai.conversation.id": state["id"]})
                raise
            finally:
                self.live.finish(owner, state["id"])
            served = reply.get("served_by") if isinstance(reply.get("served_by"), str) else selector
            served_info = info if served == selector else self._model_facts(served)[1]
            thinking_ms = self.live.get(owner, state["id"]).get("thinking_ms", 0)
            call = record_call(state, reply, served, served_info, (monotonic() - started) * 1000, thinking_ms)
            self.tracer.record("chat", served or "", started_ns, **{
                "gen_ai.request.model": selector, "gen_ai.response.model": served,
                "gen_ai.conversation.id": state["id"], "gen_ai.usage.input_tokens": call.get("input"),
                "gen_ai.usage.output_tokens": call.get("output"), "novex.tool_calls": len(reply.get("tool_calls") or [])})
            if isinstance(reply.get("routing"), dict):
                call["routing"] = reply["routing"]
                state["last_routing"] = reply["routing"]
            if self.exporter:
                self.exporter.model_call(state, started_ns, call, reply, messages)
            window = (served_info or {}).get("context") or window
            state["context"] = context_gauge(state, effective_budget(self.context_characters, window), window)
            state.pop("budget_paused", None)
            calls = reply.get("tool_calls") or []
            answer = reply.get("content")
            if not finalizing and not calls and isinstance(answer, str) and answer.strip():
                if check := self._change_check(state, every):
                    # Like Codex, the agent does not finish on untested edits: the check runs first (subject to
                    # the permission mode) and the model answers again with its result.
                    return self._request(state, check, None)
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
                    proposed = self._propose(tools, name, json.loads(raw))
                    if name in WIKI_WRITES and proposed["identity"].startswith("wiki-v2:"):
                        proposed["evidence"] = wiki.review(proposed["arguments"], name == "wiki__promote")
                    proposals.append(proposed)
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
        return self._request(state, proposal, continuation)

    def _tests_changes(self, tools):
        """Whether this session tests its own edits: a sandbox check exists and the profile keeps after_edits on."""
        verifier = getattr(self.chat_files, "verifier", None)
        return bool(verify_checks(tools)) and bool(getattr(getattr(verifier, "config", None), "after_edits", False))

    def _change_check(self, state, tools):
        """The sandbox check to run before the answer when this turn's edits are untested, else None."""
        if not self._tests_changes(tools) or not untested_changes(state["history"]):
            return None
        if state["steps"] >= self.max_tool_steps:
            return None
        check = self._propose(tools, "repo__verify", {"check": default_check(verify_checks(tools))})
        check["proposed_by"] = CHANGE_CHECK
        return check

    def _request(self, state, proposal, continuation):
        """Prepare a proposal's review details, apply any standing approval and queue it."""
        if proposal["identity"].startswith("compiled-v1:") and proposal["policy"] == "confirm":
            proposal["knowledge_review"] = self.knowledge.prepare(state, proposal)
        if (proposal["tool"] in WIKI_WRITES and proposal["identity"].startswith("wiki-v2:")
                and not proposal.get("evidence")):
            proposal["evidence"] = self.chat_files(None, state["shared_path"]).wiki.review(
                proposal["arguments"], proposal["tool"] == "wiki__promote")
        if proposal["tool"] == "repo__edit" and proposal.get("boundary") == "checkout":
            files = self.chat_files(None, state["shared_path"])
            proposal["file_version"] = files.edit_version(proposal["arguments"]["path"])
        consume_step(state, self.max_tool_steps)
        # One fixed order for every call: hooks, deny rules, ask rules, the mode, allow rules, then a person.
        verdict = self.hooks.decide(self.hook_payload(state, proposal)) if self.hooks else Verdict()
        outcome = review(self.effective_mode(state), proposal, self.rules_for(state), verdict, self.auto_tools)
        if outcome.decision == "deny":
            # Like an invalid call, a refused one goes back to the model with the reason; nothing runs.
            record_result(state, proposal, {"error": outcome.reason, "blocked_by": outcome.source})
            if not state.get("tool_batch", {}).get("remaining"):
                state.pop("tool_batch", None)
            done = state["direct"] and not state.get("tool_batch")
            state.update(status="done" if done else "queued", pending=None, message=outcome.reason)
            return "tool_denied", continuation
        granted = outcome.grant
        # The policy stays "confirm" when a mode grants the call, so recovery and failure handling still
        # treat its outcome as an external effect.
        if granted and granted != "read":
            proposal["approval"] = granted
        elif outcome.reason:
            # An ask rule or hook: shown on the approval card, and no mode upgrade would skip it.
            proposal["review_reason"] = outcome.reason
        elif not granted and (upgrade := upgrade_mode(state, proposal, self.auto_tools)) \
                and upgrade not in self.disabled_modes:
            # A display hint for clients offering "allow and stop asking"; approval still needs a person.
            proposal["upgrade"] = upgrade
        state["pending"] = proposal
        state["status"] = "approved" if granted else "awaiting_approval"
        state["message"] = ("Reading from external tool." if granted == "read" else
                            "Approved by a permission rule." if granted == "rule" else
                            "Approved by a hook." if granted == "hook" else
                            f"Approved by {granted} mode." if granted else "Review tool and arguments.")
        if not granted and self.hooks:
            self.hooks.emit("approval.requested", self.hook_payload(state, proposal))
        return "tool_requested", continuation

    def rules_for(self, state):
        """The permission rules for this session: the service's, plus a trusted shared project's own."""
        selection = state.get("shared_path")
        if self.project_settings and selection and selection.get("kind") == "folder":
            project = self.project_settings(selection["path"])
            if project and project.get("permissions"):
                return self.permissions.with_project(project["permissions"])
        return self.permissions

    def effective_mode(self, state):
        """The session as the permission checks see it: a mode turned off by settings counts as manual."""
        if state.get("approval_mode") in self.disabled_modes:
            return {**state, "approval_mode": "manual"}
        return state

    def still_granted(self, state, call):
        """Whether a standing grant (mode, rule or hook) still holds when its call is dispatched."""
        verdict = Verdict("allow", source="earlier hook") if call.get("approval") == "hook" else Verdict()
        outcome = review(self.effective_mode(state), call, self.rules_for(state), verdict, self.auto_tools)
        return outcome.decision == "grant" and outcome.grant != "read"

    @staticmethod
    def hook_payload(state, proposal=None, **extra):
        """What hooks see: ids, mode and the call as shown on its approval card; never secrets or results."""
        payload = {"session": state["id"], "turn": state.get("turn_started_ns"),
                   "mode": "plan" if state.get("plan_mode") else state.get("approval_mode", "manual"),
                   "remote": bool(state.get("remote_turn")), "folder": (state.get("shared_path") or {}).get("path")}
        if proposal:
            payload.update(tool=proposal["tool"], call_id=proposal["id"], arguments=proposal.get("arguments"),
                           boundary=proposal.get("boundary"), policy=proposal.get("policy"),
                           proposed_by=proposal.get("proposed_by"))
        return {**payload, **extra}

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

    def _helper_changes(self, state, result, tools, delegation):
        """Turn delegated assistants' proposals into edit and create calls, and leave a summary in their rows.
        When any change is queued and the session has the sandbox ``repo__verify``, one final check (the
        delegation's ``final_check``, else the project's test check) is queued after them on a disposable
        copy, subject to the same permissions as a direct verification request.

        Each becomes a normal ``repo__edit`` or ``repo__write`` proposal: validated against the session's current
        tools, approved by the user or the standing mode one at a time, checkpointed and rewindable. An edit must
        still match the file when it runs and a create refuses an existing file, so a change based on an older
        version fails instead of overwriting newer work. Plan mode, a profile without editing, or the remaining tool
        steps can stop a proposal from being queued; its row then says why."""
        if not isinstance(result, list):
            return []
        remaining = state.get("tool_batch", {}).get("remaining", [])
        changes, room = [], self.max_tool_steps - state["steps"] - len(remaining)
        for number, row in enumerate(result, 1):
            if not isinstance(row, dict) or not isinstance(row.get("proposals"), list):
                continue
            summary = []
            for item in row.pop("proposals"):
                arguments = item.get("arguments") or {}
                entry = {"path": arguments.get("path"), "change": "edit" if item.get("tool") == "repo__edit" else "create"}
                if item.get("tool") not in tools or tools[item["tool"]].policy != "confirm":
                    entry["queued"] = "no: this mode or profile does not allow file changes"
                elif len(changes) >= room:
                    entry["queued"] = "no: the request has no tool steps left"
                else:
                    try:
                        proposal = self._propose(tools, item["tool"], arguments)
                    except ValueError as exc:
                        entry["queued"] = f"no: {exc}"
                    else:
                        proposal["proposed_by"] = f"helper {number}" + (f" ({row['role']})" if row.get("role") else "")
                        proposal.update(delegation_id=delegation["id"], helper_index=number)
                        changes.append(proposal)
                        entry["queued"] = "yes"
                summary.append(entry)
            row["changes"] = summary
        checks = verify_checks(tools)
        chosen = delegation["arguments"].get("final_check")
        name = chosen if chosen in checks else None
        name = name or default_check(checks)
        if changes and name:
            if len(changes) < room:
                final = self._propose(tools, "repo__verify", {"check": name})
                final["proposed_by"] = "final check of the helpers' combined changes"
                final["delegation_id"] = delegation["id"]
                changes.append(final)
            else:
                result[0]["final_check_skipped"] = "No tool steps left to verify the combined changes."
        return changes

    @staticmethod
    def _request_final(state, reason):
        state.update(finalize_reason=reason, message="Preparing an answer from the available results.", status="queued")
        return "finalizing", None

    def _propose(self, tools, name, arguments):
        tool = tools.get(name)
        if not tool:
            raise ValueError(f"Tool is unavailable or unauthorized: {name}")
        arguments = repair_arguments(tool, arguments)
        validate_call(tool, arguments)
        proposal = ToolCall.propose(tool, arguments)
        if name == "repo__verify" and getattr(self.chat_files, "verifier", None):
            proposal["verification"] = self.chat_files.verification_details(arguments)
        return proposal

    def dispatch_one(self, job=None, *, lease=None):
        """Run one step of one session: a model call or an approved tool call (see _dispatch_one)."""
        if not self.tracer.enabled:
            return self._dispatch_one(job, lease=lease)
        with self.tracer.span("agent", self.name, **{"gen_ai.agent.name": self.name}) as span:
            return self._dispatch_one(job, lease=lease, span_out=span)

    def _dispatch_one(self, job=None, *, lease=None, span_out=None):
        if getattr(self.store, "fenced", False) and not lease:
            raise RuntimeError("Claim a session step before dispatch.")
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
        if span_out is not None:
            span_out.set(**{"gen_ai.conversation.id": state["id"], "novex.step": state["status"]})
        tool_started_ns = None
        expected = state["sequence"]
        artifacts = []
        attempted = False
        span = result = None
        continuation = None
        started = monotonic()
        try:
            registry = self._session_registry(owner, state)
            known = state.get("pending") or next(iter(state.get("tool_batch", {}).get("remaining", [])), None)
            direct = state["history"][-1]["content"].split(maxsplit=2) if state.get("direct") and not known else []
            if state.get("finalize_reason") or (not known and state["steps"] >= self.max_tool_steps):
                tools = {}
            elif (state.get("direct") and ((known and known["tool"] == INSPECT.name)
                  or (len(direct) > 1 and direct[1] == INSPECT.name))):
                # Operator diagnostics use the ordinary turn and receipt path without exposing maintenance
                # operations to models, remote senders, or third-party tool servers.
                tools = {INSPECT.name: INSPECT} if owner == "local" and not state.get("remote_turn") else {}
            elif known and known["tool"] != SEARCH.name and hasattr(registry, "discover_call"):
                tools = registry.discover_call(known["tool"])
            elif (len(direct) > 1 and direct[1].startswith(("wiki__", "skill__", "knowledge__"))
                  and hasattr(registry, "discover_call")):
                tools = registry.discover_call(direct[1])
            else:
                tools = registry.discover()
            # Plan mode researches with read tools only; nothing that changes state is offered or dispatched.
            if state.get("read_only") or state.get("plan_mode"):
                tools = {name: tool for name, tool in tools.items() if tool.policy == "read"}
            if known and known["tool"] == SEARCH.name and known["identity"] == SEARCH.identity:
                tools[SEARCH.name] = SEARCH
            if state["status"] == "queued":
                try:
                    kind, continuation = self._plan(owner, state, tools, lease)
                finally:
                    expected = state["sequence"]
            else:
                call = state["pending"]
                tool = resolve_tool(tools, call)
                if tool.identity.startswith("compiled-v1:") and tool.policy == "confirm":
                    if call.get("knowledge_review") != self.knowledge.prepare(state, call):
                        raise ValueError("Approved source, provider or version changed. Review a fresh request.")
                # A standing grant may have been revoked between planning and dispatch, including
                # across an upgrade. Only an explicit decision can release a newly gated action.
                if call.get("approval") and not self.still_granted(state, call):
                    call.pop("approval", None)
                    call.pop("upgrade", None)
                    state.update(status="awaiting_approval", message="Standing permission changed. Review this action.")
                    state["revision"] += 1
                    if self.store.advance(owner, state, expected, "tool_requested", lease=lease) and self.exporter:
                        self.exporter.submit(state, "tool_requested")
                    return True
                if call.get("file_version"):
                    files = self.chat_files(None, state["shared_path"])
                    if files.edit_version(call["arguments"]["path"]) != call["file_version"]:
                        raise ValueError("File changed after the edit was proposed. Review the latest file before retrying.")
                state.update(status="executing", message="External tool in progress.")
                if not self.store.advance(owner, state, expected, "tool_started", lease=lease):
                    return True
                expected = state["sequence"]
                if self.exporter:
                    span = self.exporter.submit(state, "tool_started")
                attempted = True
                tool_started_ns = time_ns()
                checkpoint = self._before_edit(owner, state, call)
                if tool is INSPECT:
                    selection = state.get("shared_path")
                    wiki = (self.chat_files(None, selection).wiki if self.chat_files and selection
                            and selection["kind"] == "folder" else None)
                    result = inspect_knowledge(self._skills_view(owner, state), wiki,
                                               state.get("retrieval", {}), **call["arguments"])
                    if self.knowledge and wiki and call["arguments"]["action"] in ("search", "status", "explain"):
                        action = call["arguments"]["action"]
                        if action == "search":
                            data = self.knowledge.search(state, call["arguments"]["query"])
                        elif action == "status":
                            data = self.knowledge.invoke(state, {**call, "tool": "knowledge__status"})
                        else:
                            data = state.get("compiled_selection", {})
                        if data.get("generation") or action == "status":
                            result["compiled"] = data
                elif tool.identity.startswith("compiled-v1:"):
                    result = self.knowledge.invoke(state, call)
                elif tool is SEARCH:
                    result = matching_tools({k: v for k, v in tools.items() if k != SEARCH.name}, **call["arguments"])
                    names = [item["name"] for item in result["tools"]]
                    state["discovered_tools"] = list(dict.fromkeys(names + state.get("discovered_tools", [])))[:9]
                elif hasattr(registry, "invoke_with_progress"):
                    reporting = Lock()
                    saved = [0.0]
                    def progress(child, phase, detail=None):
                        """Record one helper's task row and token use; returns a budget stop reason or None."""
                        nonlocal expected
                        with reporting:
                            key = f"{call['id']}/{child}"
                            before = state.get("children", {}).get(key)
                            state.setdefault("children", {})[key] = ("started" if phase in {"working", "shared"}
                                                                     else phase)
                            track_helper(state, key, call["id"], child, phase, detail or {})
                            if self.hooks and phase not in {"working", "shared"}:
                                self.hooks.emit("subagent.stop", self.hook_payload(
                                    state, helper=child, call_id=call["id"], status=phase))
                            elif self.hooks and phase == "working" and before is None:
                                self.hooks.emit("subagent.start", self.hook_payload(
                                    state, helper=child, call_id=call["id"]))
                            if phase == "shared":
                                record_finding(state, call["id"], child, detail or {})
                            usage = (detail or {}).get("usage")
                            if phase == "working" and usage:
                                self._record_helper_call(state, detail)
                            # Working updates are saved at most once a second; in between, a cheap read of the
                            # session still notices a cancel, so no helper starts another step after one.
                            if phase != "working" or monotonic() - saved[0] >= 1:
                                if not self.store.advance(owner, state, expected, "subagent_" + phase, lease=lease):
                                    raise Conflict("Delegation superseded.")
                                expected = state["sequence"]
                                saved[0] = monotonic()
                            elif self.get(owner, state["id"])["sequence"] != expected:
                                raise Conflict("Delegation superseded.")
                            return budget_stop(state, self.budget)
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
                if tool.name.startswith("knowledge__"):
                    result = bounded_result(result)
                remember_read(state, call, result)
                if call["tool"] in WIKI_WRITES:
                    state.pop("verified_this_turn", None)
                    state.pop("wiki_matches", None)
                if call["tool"] in {"repo__edit", "repo__write", "repo__shell"}:
                    state.pop("verified_this_turn", None)
                if call["tool"] == "repo__verify":
                    # Preserve evidence independently of truncated output, compaction and later model claims.
                    state["last_verification"] = {
                        "id": call["id"], "check": call["arguments"].get("check", "custom"),
                        "passed": isinstance(result, dict) and result.get("passed") is True,
                    }
                    state["verified_this_turn"] = state["last_verification"]["passed"]
                result, artifacts = extract_artifacts(result, call["id"])
                if artifacts:
                    state.setdefault("artifacts", []).extend(result["artifacts"])
                changes = (self._helper_changes(state, result, tools, call)
                           if call["tool"] == "delegate_research" else [])
                content = record_result(state, call, result)
                if not state.get("tool_batch", {}).get("remaining"):
                    state.pop("tool_batch", None)
                if changes:
                    # Helpers' proposals run as a batch after the delegation, each through the normal approval gate.
                    batch = state.setdefault("tool_batch", {"remaining": [], "history_index": len(state["history"])})
                    batch["remaining"].extend(changes)
                complete = state["direct"] and not state.get("tool_batch")
                state.update(status="done" if complete else "queued", pending=None, message=content)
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
        if tool_started_ns is not None:
            self.tracer.record("tool", call["tool"], tool_started_ns, **{
                "gen_ai.tool.name": call["tool"], "gen_ai.tool.call.id": call["id"],
                "gen_ai.conversation.id": state["id"], "novex.tool.boundary": call.get("boundary"),
                "novex.tool.status": state["status"], "novex.tool.approval": call.get("approval") or "person"})
        state["last_step_ms"] = round((monotonic() - started) * 1000, 1)
        if self.store.advance(owner, state, expected, kind, artifacts, continuation=continuation, lease=lease):
            if self.exporter:
                self.exporter.submit(state, kind)
            if self.hooks:
                if attempted:
                    self.hooks.emit("tool.after", self.hook_payload(state, call, status=state["status"],
                                                                    ok=kind == "tool_completed"))
                if state["status"] in TURN_ENDS:
                    self.hooks.emit("turn.end", self.hook_payload(state, status=state["status"]))
            if self.knowledge and owner == "local" and state["status"] == "done" and state.get("question_pointer"):
                try:
                    self.knowledge.consolidate(state)
                except Exception as exc:
                    logging.getLogger(__name__).warning("Knowledge pointer unavailable (%s)", type(exc).__name__)
        return True
