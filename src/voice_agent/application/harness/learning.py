"""Turn ratings into bounded, reviewable project guidance without learning arbitrary instructions."""
from collections import Counter
from hashlib import sha256
import json
import os
import re
from time import time_ns
from uuid import uuid4

from voice_agent.application.artifacts import tool_payload
from voice_agent.application.tool_activity import result_metrics, turn_tool_results
from voice_agent.domain import Conflict
from .learning_rules import RULES, evaluate, fingerprint, matches
from .retrieval import objective


COMMANDS = {"/rate", "/feedback", "/reflect", "/learn", "/learning", "/improvements", "/regressions", "/rollback"}
RATINGS = {"good", "fine", "bad", "skip"}
KEYWORDS = {"verify": "untested skipped checks verification verify tests",
            "execution": "crash failed error execution broken",
            "permissions": "permission permissions approval denied unauthorized",
            "instructions": "ignored instruction instructions constraint",
            "accuracy": "wrong incorrect inaccurate hallucination",
            "tools": "tool tools", "tokens": "tokens cost expensive", "speed": "slow latency stuck"}


def scope(state):
    selection = state.get("shared_path") or {}
    path = selection.get("path")
    return sha256(os.path.normcase(path).encode()).hexdigest() if path else "personal"


def eligible(state, *, account_rating=False):
    return bool(state.get("turn_started_ns") and state.get("status") in {"done", "failed", "cancelled", "ended"}
                and not state.get("pending") and not state.get("archived") and (account_rating or not state.get("remote_turn"))
                and not state.get("learning_detached") and state.get("rated_turn") != state["turn_started_ns"])


def reflect(state):
    """Reduce the latest objective's actual tool outcomes to anonymous observations."""
    calls = turn_tool_results(state.get("history", []))
    errors = edits = declined = 0
    failed = False
    for function, raw in calls:
        try:
            payload = tool_payload(json.loads(raw))
            metrics = result_metrics(payload)
            if isinstance(payload, dict) and payload.get("passed") is False:
                metrics["tool_error"] = True
        except (TypeError, ValueError):
            payload, metrics = None, {}
        # A declined action is the permission gate working, not a tool failure.
        refused = isinstance(payload, dict) and payload.get("declined") is True
        declined += int(refused)
        failed = not refused and bool(metrics.get("tool_error") or metrics.get("exit_code", 0))
        errors += int(failed)
        if not failed and function["name"] in {"repo__edit", "repo__write", "worker__edit", "worker__write"}:
            edits += 1
    usage = state.get("turn_usage", {})
    if usage.get("turn") != sum(m.get("role") == "user" for m in state.get("history", [])):
        usage = {}
    verified = state.get("verified_this_turn") is True
    # Objective outcomes: an answer after a failed final step, or edits never checked, deserve review
    # whatever the rating says.
    return dict(calls=len(calls), failures=errors, edits=edits, verified=verified,
                tokens=usage.get("input", 0) + usage.get("output", 0), model_ms=usage.get("ms", 0),
                declined=declined, failed_last=failed, unverified_edits=edits if not verified else 0)


def arabic_forms(words):
    """Unify alef variants and drop a leading definite article, so "الأداة" matches "أداة"."""
    forms = set()
    for word in words:
        plain = re.sub("[\u0623\u0625\u0622]", "\u0627", word)
        forms.add(plain)
        if plain.startswith("\u0627\u0644") and len(plain) > 3:
            forms.add(plain[2:])
    return forms


def classify(note, facts, rating):
    words = set(re.findall(r"[^\W_]+", re.sub("[\u064b-\u065f\u0640]", "", note.casefold())))
    inferred = next((k for k, v in KEYWORDS.items() if words.intersection(v.split())), None)
    if not inferred:
        arabic = {"verify": "اختبار الاختبارات اختبر يختبر فحص تحقق التحقق",
                  "accuracy": "خطأ خاطئ غلط دقة الدقة هلوسة", "execution": "تعطل التنفيذ تشغيل فشل",
                  "tools": "أداة الأدوات الادوات", "instructions": "تعليمات التعليمات تجاهل",
                  "speed": "بطيء بطيئ بطيئة بطء عالق", "tokens": "مكلف غالي تكلفة",
                  "permissions": "إذن صلاحيات الأذونات الصلاحيات"}
        stems = arabic_forms(words)
        inferred = next((k for k, v in arabic.items() if stems.intersection(arabic_forms(v.split()))), None)
    if inferred:
        return inferred
    if facts["failures"] and rating != "good":
        return "execution"
    if facts["edits"] and (facts["verified"] or rating != "good"):
        return "verify"
    if rating == "good" and facts["calls"]:
        return "tools"
    return "other"


def guidance(store, owner, state):
    """Match only reviewed versions. A changed template must be reviewed again."""
    if state.get("remote_turn") or not hasattr(store, "learning_items"):
        return ""
    rows = store.learning_items(owner, scope(state), active=True)
    selected = []
    for row in rows:
        reason = row["reason"]
        if (matches(reason, objective(state)) and row["fingerprint"] == fingerprint(reason)
                and row.get("checks") == evaluate(reason, row["trigger"]) and all(row["checks"].values())):
            selected.append(row)
            if len(selected) == 2:
                break
    if selected:
        state["retrieval"]["reviewed_lessons"] = len(selected)
        return "\nReviewed task guidance (subject to current permissions):\n" + "\n".join(
            RULES[r["reason"]][1] for r in selected)
    return ""


def present(row):
    """Expose only catalogue content and the review identity, never raw user input."""
    reason = row["reason"]
    stale = reason not in RULES or fingerprint(reason) != row["fingerprint"]
    return dict(id=row["id"], status=row["status"], version=row["version"], reason=reason, stale=stale,
                advice="Template changed. Retire this version." if stale else RULES[reason][1],
                checks=row.get("checks", {}), trigger=row["trigger"])


def validate_state(state, revision, project):
    if state["revision"] != revision or project != scope(state):
        raise Conflict("Session changed. Review the current revision.")
    if state["status"] not in {"ready", "done", "failed", "cancelled", "ended"} or state.get("pending") or state.get("archived"):
        raise Conflict("Finish the current operation and unarchive this session first.")


def review_target(state, rows, identity, action):
    row = next((r for r in rows if r["id"] == identity and r["status"] != "rating"), None)
    result = state.get("learning_result", {})
    allowed = {"test": {"draft"}, "approve": {"tested"}, "reject": {"draft", "tested"}, "rollback": {"active"}}
    if (not row or row["status"] not in allowed[action] or result.get("revision") != state["revision"]
            or present(row) not in result.get("items", [])):
        raise Conflict("Review /improvements at the current revision before taking this action.")
    if action in {"test", "approve"} and present(row)["stale"]:
        raise Conflict("The template changed. Reject the old draft and create a new one.")
    return row


def execute(harness, owner, sid, text, revision, key, remote, *, account_rating=False):
    """Apply a learning command through the journal. Sandbox work stays outside database locks."""
    command, *args = text.strip().split(maxsplit=1)
    arg = args[0].strip() if args else ""
    if remote and not (account_rating and command in {"/rate", "/feedback"}):
        raise Conflict("Use an authenticated local Novex client to manage private feedback.")
    if not isinstance(key, str) or not key.strip() or len(key) > 128:
        raise ValueError("Supply a command ID of 1 to 128 characters.")
    if len(arg) > 500:
        raise ValueError("Feedback is limited to 500 characters.")
    state = harness.get(owner, sid)
    project = scope(state)
    # Receipts must distinguish retries without retaining an optional comment.
    signature = ["learning", sid, revision, sha256(text.encode()).hexdigest()]
    action, _, identity = arg.partition(" ")
    if command == "/rollback":
        action, identity = "rollback", arg
    if command == "/learn" and action == "rollback":
        raise ValueError("Use /rollback ID.")
    review = command == "/rollback" or (command == "/learn" and action in {"test", "approve", "reject"})
    tested = None
    if review and action == "test" and not harness.store.received(owner, key):
        validate_state(state, revision, project)
        rows = harness.store.learning_items(owner, project)
        target = review_target(state, rows, identity, action)
        if owner != "local" or not harness.learning_test or state.get("read_only") or state.get("plan_mode"):
            raise Conflict("Testing needs the local operator, Docker and a writable session outside plan mode.")
        tested = harness.learning_test(target["reason"], target["trigger"])
        if tested != evaluate(target["reason"], target["trigger"]) or not all(tested.values()):
            raise ValueError("The isolated regression failed. The lesson remains inactive.")

    def apply(current, rows):
        validate_state(current, revision, project)
        version = max((r["version"] for r in rows), default=0) + 1
        ratings = [r for r in rows if r["status"] == "rating"]
        live = [r for r in rows if r["status"] in {"draft", "tested", "active"}]
        changes, items = [], []
        result = dict(command=command, revision=revision + 1, scope="personal" if project == "personal" else "project")
        kind = "learning_inspected"
        if review:
            row = review_target(current, rows, identity, action)
            if action in {"test", "approve"} and (owner != "local" or current.get("read_only") or current.get("plan_mode")):
                raise Conflict("Use the writable local session outside plan mode to test or publish lessons.")
            if action == "approve":
                expected = evaluate(row["reason"], row["trigger"])
                if not all(expected.values()) or row.get("checks") != expected:
                    raise Conflict("A passing isolated test is required.")
                row.pop("session", None)
            if action == "test":
                if not tested:
                    raise Conflict("Missing isolated test result.")
                row["checks"] = tested
            status = {"test": "tested", "approve": "active", "reject": "rejected", "rollback": "rolled_back"}[action]
            row.setdefault("prior", []).append({k: row[k] for k in ("version", "status", "reason", "at")})
            row.update(status=status, version=version, at=time_ns())
            changes.append(row)
            items.append(present(row))
            kind = "lesson_" + status
            result["summary"] = f"Lesson {identity} · {status.replace('_', ' ')}."
        elif command in {"/rate", "/feedback", "/learn"}:
            facts = reflect(current)
            if command == "/learn":
                reason = arg or classify("", facts, "bad")
                if reason not in RULES:
                    raise ValueError("Choose a lesson with /learn " + " | ".join(RULES))
                result["summary"] = "Review the proposed guidance."
                kind = "lesson_proposed"
            else:
                if not eligible(current, account_rating=account_rating):
                    raise Conflict("Rate a completed, unrated local turn in its original workspace.")
                rating, _, detail = arg.partition(" ")
                if rating not in RATINGS or (rating == "skip" and detail):
                    raise ValueError("Use /rate good|fine|bad [reason] [optional explanation] or /rate skip.")
                current["rated_turn"] = current["turn_started_ns"]
                reason, _, note = detail.partition(" ")
                if reason not in {*RULES, "other"}:
                    reason = classify(detail, facts, rating)
                elif reason == "other" and note:
                    reason = classify(note, facts, rating)
                kind = "feedback_skipped" if rating == "skip" else "session_rated"
                result["summary"] = "Survey dismissed."
                if rating == "skip":
                    reason = "other"
                else:
                    changes.append(dict(id=uuid4().hex, status="rating", session=sid, version=version,
                                        at=time_ns(), rating=rating, reason=reason, facts=facts))
                    result.update(rating=rating, reason=reason, facts=facts,
                                  summary=f"Recorded {rating} · {reason}. Optional wording was discarded.")
                    if rating in {"bad", "fine"}:
                        result["lines"] = ["To check future versions of Novex against this request, save it as a test: "
                                           "/case save (add --contains TEXT, --uses TOOL or --avoids TOOL)."]
            if reason in RULES:
                row = next((r for r in live if r["reason"] == reason), None)
                if not row:
                    words = set(re.findall(r"[^\W_]+", objective(current)[:4000].casefold()))
                    trigger = next((w for w in RULES[reason][0].split() if w in words), "")
                    row = dict(id=uuid4().hex[:16], status="draft", session=sid, version=version + 1,
                               at=time_ns(), reason=reason, fingerprint=fingerprint(reason), trigger=trigger)
                    changes.append(row)
                items.append(present(row))
        elif arg:
            raise ValueError("This inspection command takes no arguments.")
        elif command == "/reflect":
            facts = reflect(current)
            issue = classify("", facts, "bad")
            hint = f" Consider /learn {issue}." if issue != "other" else ""
            result.update(summary="Latest turn · observed tool and model activity." + hint, facts=facts)
        elif command == "/improvements":
            items = [present(r) for r in live]
            result["summary"] = f"{len(items)} open or active lessons."
        elif command == "/regressions":
            issues = Counter(r["reason"] for r in ratings if r["rating"] in {"fine", "bad"})
            result.update(summary="Issues from the latest 50 ratings.", issues=dict(issues),
                          recurring=[k for k, count in issues.items() if count > 1])
            items = [present(r) for r in live if r["reason"] in issues]
        else:
            timeline = [entry for row in rows for entry in [row, *row.get("prior", [])]]
            result.update(summary="Recent learning history · up to 50 ratings.",
                          ratings=dict(Counter(r["rating"] for r in ratings)),
                          history=[{k: r[k] for k in ("version", "status", "reason", "rating", "at") if k in r}
                                   for r in sorted(timeline, key=lambda r: -r["version"])[:20]])
        result["items"] = items
        current.update(learning_result=result, revision=revision + 1)
        return current, kind, changes

    return harness.store.command(owner, sid, key, signature, apply, learning_scope=project)
