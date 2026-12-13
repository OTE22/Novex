"""Consent, review and offline delivery for a locally installed developer's optional feedback hub."""
import asyncio
from hashlib import sha256
import hmac
import json
import logging
import re
from time import time
from uuid import uuid4

import httpx

from voice_agent.config import validate_endpoint
from voice_agent.domain import Conflict


SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback_preferences (
    target TEXT PRIMARY KEY, enabled INTEGER, revision INTEGER);
CREATE TABLE IF NOT EXISTS feedback_outbox (
    id TEXT PRIMARY KEY, target TEXT, session TEXT, turn TEXT, version INTEGER, payload TEXT,
    pending INTEGER, attempts INTEGER, due DOUBLE PRECISION, UNIQUE(target,session,turn));
CREATE INDEX IF NOT EXISTS feedback_due ON feedback_outbox(target,pending,due);
"""


def withdraw(db, session=None, target=None):
    """Replace payloads by deletion requests. Never copy conversation IDs to the hub."""
    if session is None and target is None:
        raise ValueError("Select a session or a feedback destination.")
    query = "session=?" if session is not None else "target=?"
    db.execute("""UPDATE feedback_outbox SET version=3,payload=NULL,pending=1,attempts=0,due=0
                  WHERE version<3 AND """ + query, (session if session is not None else target,))


def scrub(text):
    """Reduce common sensitive content before review. Human inspection is still necessary."""
    text = re.sub(r"\x60\x60\x60.*?(?:\x60\x60\x60|\Z)", "[code removed]", text, flags=re.S)
    text = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)",
                  "[key removed]", text, flags=re.S)
    text = re.sub(r"(?im)^.*(?:password|secret|authorization|bearer |token\s*[:=]|api[_ -]?key).*?$",
                  "[sensitive line removed]", text)
    text = re.sub(r"(?i)https?://\S+|[a-z]:[\\/][^\n]+|(?<!\w)/[\w.-]+/[^\n]+", "[location removed]", text)
    text = re.sub(r"\S+@\S+\.\S+|(?:sk-|ghp_|github_pat_|xox[baprs]-)\S+|[a-zA-Z0-9_+/=-]{32,}",
                  "[redacted]", text)
    text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", text)
    return text.strip()[:4000]


def rating_data(state):
    rating = state["learning_result"]
    model = (state.get("last_call") or {}).get("model") or "unknown"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}", model) or scrub(model) != model:
        model = "custom"
    facts = rating["facts"]
    return {"rating": rating["rating"], "reason": rating["reason"], "model": model,
            "verified": bool(facts["verified"]), "tool_failed": facts["failures"] > 0}


class FeedbackClient:
    """Pin consent and retry state to one URL and installation token. Never send a prompt or raw event."""

    def __init__(self, store, url, token):
        self.store = store
        self.url = validate_endpoint(url).rstrip("/")
        if len(token) < 32 or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("Configure a separate feedback upload credential of at least 32 characters.")
        self._token = token
        self.target = sha256((self.url + "\0" + token).encode()).hexdigest()

    def status(self, db=None):
        if db is None:
            with self.store._connection() as conn:
                return self.status(conn)
        pref = db.execute("SELECT * FROM feedback_preferences WHERE target=?", (self.target,)).fetchone()
        row = db.execute("""SELECT COUNT(*) AS queued, MAX(attempts) AS attempts FROM feedback_outbox
                            WHERE pending=1 AND target=?""", (self.target,)).fetchone()
        return {"destination": self.url, "enabled": bool(pref and pref["enabled"]),
                "revision": pref["revision"] if pref else 0, "queued": row["queued"],
                "retrying": bool(row["attempts"])}

    def set_enabled(self, enabled, revision, destination):
        with self.store._connection(write=True) as db:
            current = self.status(db)
            if destination != self.url or revision != current["revision"]:
                raise Conflict("Review current sharing settings.")
            db.execute("""INSERT INTO feedback_preferences VALUES(?,?,?)
                          ON CONFLICT(target) DO UPDATE SET enabled=excluded.enabled,revision=excluded.revision""",
                       (self.target, int(enabled), revision + 1))
            if not enabled:
                withdraw(db, target=self.target)
            return self.status(db)

    def record(self, db, state):
        if self.status(db)["enabled"] and not state.get("remote_turn"):
            db.execute("""INSERT INTO feedback_outbox VALUES(?,?,?,?,1,?,1,0,0)
                          ON CONFLICT(target,session,turn) DO NOTHING""",
                       (uuid4().hex, self.target, state["id"], str(state["rated_turn"]), json.dumps(rating_data(state))))

    def review(self, sid, confirmation=None):
        with self.store._connection(write=confirmation is not None) as db:
            state = self.store._load(db, "local", sid)
            report = state.get("learning_result") or {}
            history = state.get("history") or []
            if (state.get("remote_turn") or state.get("direct") or state.get("learning_detached")
                    or not state.get("rated_turn") or state["rated_turn"] != state.get("turn_started_ns")
                    or report.get("revision") != state["revision"] or "rating" not in report
                    or state["status"] != "done" or not history or history[-1].get("role") != "assistant"
                    or history[-1].get("content") != state["message"] or not state.get("last_call")):
                raise Conflict("Rate a completed local model answer first, then preview it before continuing.")
            payload = dict(rating_data(state), response=scrub(state["message"]))
            if not payload["response"]:
                raise Conflict("No response text to share.")
            pref = self.status(db)
            key = (self.target, sid, str(state["rated_turn"]))
            fingerprint = json.dumps([*key, state["revision"], pref["revision"], payload], sort_keys=True)
            approval = hmac.new(self._token.encode(), fingerprint.encode(), "sha256").hexdigest()[:20]
            if confirmation is None:
                return {"destination": self.url, "payload": payload, "confirmation": approval}
            if not hmac.compare_digest(approval.encode(), confirmation.encode()):
                raise Conflict("The response or sharing settings changed. Preview again.")
            row = db.execute("SELECT version FROM feedback_outbox WHERE target=? AND session=? AND turn=?", key).fetchone()
            if row and row["version"] == 3:
                raise Conflict("This contribution was withdrawn.")
            db.execute("""INSERT INTO feedback_outbox VALUES(?,?,?,?,2,?,1,0,0)
                          ON CONFLICT(target,session,turn) DO UPDATE
                          SET version=2,payload=excluded.payload,pending=1,attempts=0,due=0
                          WHERE feedback_outbox.version=1""", (uuid4().hex, *key, json.dumps(payload)))
            return {"approved": True}

    def flush_one(self):
        with self.store._connection() as db:
            row = db.execute("""SELECT * FROM feedback_outbox WHERE target=? AND pending=1 AND due<=?
                                ORDER BY version DESC,due,id LIMIT 1""", (self.target, time())).fetchone()
        if not row:
            return False
        url = self.url + "/v1/feedback/" + row["id"]
        headers = {"Authorization": "Bearer " + self._token}
        try:
            with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
                if row["version"] == 3:
                    result = client.delete(url, headers=headers)
                else:
                    result = client.put(url, headers=headers, json=json.loads(row["payload"]))
                result.raise_for_status()
                if result.json() != {"id": row["id"], "version": row["version"]}:
                    raise ValueError("Unexpected feedback acknowledgment.")
        except (httpx.HTTPError, ValueError):
            with self.store._connection(write=True) as db:
                db.execute("""UPDATE feedback_outbox SET attempts=attempts+1,due=? WHERE id=? AND version=?""",
                           (time() + min(3600, 5 * 2 ** min(10, row["attempts"])), row["id"], row["version"]))
            return False
        with self.store._connection(write=True) as db:
            if row["version"] == 3:
                db.execute("DELETE FROM feedback_outbox WHERE id=? AND version=3", (row["id"],))
            else:
                db.execute("UPDATE feedback_outbox SET pending=0,payload=NULL WHERE id=? AND version=?",
                           (row["id"], row["version"]))
        return True

    async def run(self, stop):
        while not stop.is_set():
            try:
                if await asyncio.to_thread(self.flush_one):
                    continue
            except Exception as exc:
                logging.getLogger(__name__).warning("Feedback delivery paused (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), 3)
            except TimeoutError:
                pass
