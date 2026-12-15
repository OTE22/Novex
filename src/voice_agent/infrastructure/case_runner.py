"""Replay an owner's saved test cases against the current profile and model, in throwaway copies."""
from datetime import datetime, timezone
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread

from voice_agent.domain import Conflict


def write_workspace(folder, files):
    """Recreate a case's saved files under ``folder``; a path that would leave it is skipped."""
    root = Path(folder).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for relative, text in files.items():
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or target == root:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="")
    return root


def dataset(rows, base):
    """Evaluator cases for saved rows, writing each case's files under ``base``."""
    cases = []
    for row in rows:
        case = {key: value for key, value in row["case"].items() if key not in {"files", "source"}}
        if row["case"].get("files"):
            write_workspace(Path(base) / case["id"] / "workspace", row["case"]["files"])
            case["workspace"] = f"{case['id']}/workspace"
        cases.append(case)
    return cases


class CaseRunner:
    """Runs the owner's saved cases one run at a time, in a background thread, each in a disposable harness.

    The run uses the service's profile, model and provider keys, so it costs model calls. Edits happen only in
    a temporary copy of each case's saved files; a command that needs approval ends that case. Results are
    stored with each case, and the run's summary says which cases broke or were fixed since their last run."""

    def __init__(self, store, build, runner):
        self.store, self.build, self.runner = store, build, runner
        self.lock = Lock()
        self.state = {"running": False}

    def status(self):
        with self.lock:
            return dict(self.state)

    def start(self, owner):
        rows = self.store.eval_cases(owner)
        if not rows:
            raise Conflict("No saved test cases. After a request that went wrong, type /case save.")
        with self.lock:
            if self.state.get("running"):
                raise Conflict("Saved cases are already running.")
            self.state = {"running": True, "owner": owner, "total": len(rows),
                          "started_at": datetime.now(timezone.utc).isoformat()}
        Thread(target=self._run, args=(owner, rows), daemon=True, name="novex-cases").start()
        return self.status()

    def _run(self, owner, rows):
        summary = {"passed": [], "failed": [], "broke": [], "fixed": []}
        error = None
        try:
            before = {row["case"]["id"]: (row["result"] or {}).get("passed") for row in rows}
            with TemporaryDirectory(ignore_cleanup_errors=True) as root:
                base = Path(root) / "cases"
                cases = dataset(rows, base)
                harness = self.build(Path(root))
                try:
                    scores = self.runner(cases, harness, live=True, base=base)
                finally:
                    if getattr(harness, "mcp_stdio", None):
                        harness.mcp_stdio.close()
                    harness.store.close()
            for score in scores:
                identity, passed = score["case"], score["passed"]
                result = {"passed": passed, "checks": score.get("checks", {}), "status": score.get("status"),
                          "tool_calls": score.get("tool_calls", []), "error": score.get("error"),
                          "models": score.get("models", []), "ran_at": datetime.now(timezone.utc).isoformat()}
                self.store.record_case_result(owner, identity, result)
                summary["passed" if passed else "failed"].append(identity)
                if before.get(identity) is True and not passed:
                    summary["broke"].append(identity)
                elif before.get(identity) is False and passed:
                    summary["fixed"].append(identity)
        except Exception as exc:  # noqa: BLE001 - the status must report any failure
            logging.getLogger(__name__).warning("Saved cases failed to run (%s)", type(exc).__name__)
            error = f"{type(exc).__name__}: {' '.join(str(exc).split())[:300]}"
        with self.lock:
            self.state = {**self.state, "running": False, **summary, "error": error,
                          "finished_at": datetime.now(timezone.utc).isoformat()}
