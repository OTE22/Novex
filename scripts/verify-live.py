"""Run the Novex regression datasets in disposable sessions with separate, minimal tool profiles."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from voice_agent.config import AgentConfig

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "python:3.12-slim"
SUITES = {
    "offline": "regression/offline.json",
    "sandbox": "regression/sandbox.json",
    "model-worker": "tool_accuracy/sandbox_model.json",
    "coding": "agent/coding.json",
    "team": "agent/team.json",
    "browser": "agent/browser.json",
}


def profile_for(name, config):
    """Use the selected provider without importing a real checkout, schedules, skills or fallback models."""
    profile = config.model_dump(mode="json", include={"name", "opik_endpoint", "opik_project"})
    profile.update(everyday_tools=False, user_skills=False, opik_content=False)
    flags = []
    if name not in {"offline", "sandbox"}:
        if not config.model:
            raise ValueError("Configure the primary model before running live evaluations.")
        profile.update(config.model_dump(mode="json", include={"model", "providers", "budget"}, exclude_none=True))
        profile.setdefault("budget", {"session_tokens": 140000})
        profile["max_tool_steps"] = min(config.max_tool_steps, 20)
    if name in {"sandbox", "model-worker"}:
        profile["servers"] = {"worker": {"url": "http://127.0.0.1:8766/mcp",
                                          "tools": {"run_python": "confirm"}, "tool_timeout_seconds": 120}}
        flags.append("--sandbox-check")
    if name in {"coding", "team"}:
        profile.update(chat_file_browsing=True, chat_file_editing=True)
        flags.extend(["--live", "--check-image", IMAGE])
    if name == "team":
        profile.update(delegation=True, delegation_reads=4, delegation_helpers=2,
                       verify={"image": IMAGE, "commands": {"test": "python check_team.py"}, "timeout_seconds": 90})
    if name == "browser":
        reads = ["browser_snapshot", "browser_take_screenshot", "browser_console_messages", "browser_wait_for"]
        actions = ["browser_navigate", "browser_click", "browser_type", "browser_fill_form",
                   "browser_press_key", "browser_select_option"]
        profile.update(vision="on", servers={"browser": {
            "command": ["npx", "--offline", "-y", "@playwright/mcp@0.0.87", "--headless", "--isolated",
                        "--browser", "chrome", "--allowed-hosts", "127.0.0.1"],
            "tool_timeout_seconds": 90, "auto_mode": actions,
            "tools": {**dict.fromkeys(reads, "read"), **dict.fromkeys(actions, "confirm")}}})
        flags.append("--live")
    AgentConfig.model_validate(profile)
    return profile, flags


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--live", action="store_true", help="Use the selected provider and the local worker.")
    parser.add_argument("--require-opik", action="store_true")
    parser.add_argument("--only", nargs="+", choices=SUITES)
    parser.add_argument("--baseline-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    names = args.only or (list(SUITES) if args.live else ["offline"])
    if any(name != "offline" for name in names) and not args.live:
        parser.error("Pass --live to run the worker, provider or browser.")
    config = AgentConfig.model_validate_json(args.config.read_text(encoding="utf-8-sig"))
    if args.require_opik and not config.opik_endpoint:
        parser.error("Set opik_endpoint in the profile before requiring trace delivery.")
    out = args.output_dir or ROOT / "reports" / "verification" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if args.baseline_dir and out.resolve() == args.baseline_dir.resolve():
        parser.error("Use a separate output directory to preserve the baseline.")
    runs = []
    for name in dict.fromkeys(names):
        profile, flags = profile_for(name, config)
        if args.baseline_dir:
            baseline = args.baseline_dir / (name + ".json")
            if not baseline.is_file():
                parser.error(f"Missing baseline {baseline}.")
            flags.extend(["--baseline", str(baseline.resolve())])
        elif name in {"offline", "sandbox"}:
            baseline = "baseline.json" if name == "offline" else "sandbox-baseline.json"
            flags.extend(["--baseline", str(ROOT / "evals/regression" / baseline)])
        if args.require_opik:
            flags.append("--require-opik")
        runs.append((name, profile, flags))
    out.mkdir(parents=True, exist_ok=True)
    if any((out / (name + ".json")).exists() for name, _, _ in runs):
        parser.error("Choose a fresh output directory to preserve previous reports.")
    failed = []
    with TemporaryDirectory() as folder:
        profile_path = Path(folder) / "profile.json"
        for name, profile, flags in runs:
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            report = out / (name + ".json")
            cmd = [sys.executable, "-I", "-m", "voice_agent.evaluation", str(ROOT / "evals" / SUITES[name]),
                   "--config", str(profile_path), "--output", str(report.resolve()), *flags]
            result = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.DEVNULL)
            if result.returncode or not report.is_file():
                failed.append(name)
            print(name, "failed" if name in failed else "passed", report, flush=True)
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
