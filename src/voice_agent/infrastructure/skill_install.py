"""Install skills from the internet or a folder only after NVIDIA SkillSpector finds them safe."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from voice_agent.application.harness.skill_manager import NAME, front_matter
from voice_agent.home import user_skills

MAX_FILES = 300
MAX_BYTES = 10 * 1024 * 1024
SCAN_SECONDS = 600
# SkillSpector's risk bands: 0-20 low (safe), 21-50 medium (caution), above 50 do not install.
SAFE_SCORE = 20
CAUTION_SCORE = 50
INSTALL_HINT = "Install it with: uv tool install --python 3.13 git+https://github.com/NVIDIA/skillspector.git"


class SkillRefused(ValueError):
    """A skill was not installed: unsafe, malformed or unscannable. The message says why."""


def scanner():
    path = shutil.which("skillspector")
    if not path:
        raise SkillRefused("SkillSpector is not installed, so no skill can be checked. " + INSTALL_HINT)
    return path


def github_source(url):
    """(clone URL, branch or None, subfolder) for a GitHub repository or ``/tree/<branch>/<path>`` URL."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in {"github.com", "www.github.com"}:
        raise SkillRefused("Give a local folder or an https://github.com/ repository URL.")
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) < 2 or not all(re.fullmatch(r"[A-Za-z0-9._-]+", s) for s in segments[:2]):
        raise SkillRefused("The GitHub URL must name an owner and a repository.")
    repo = f"https://github.com/{segments[0]}/{segments[1].removesuffix('.git')}.git"
    if len(segments) >= 4 and segments[2] in {"tree", "blob"}:
        return repo, segments[3], "/".join(segments[4:])
    return repo, None, ""


def fetch(source, quarantine):
    """Copy or clone the source into the quarantine folder; returns the folder to inspect."""
    local = Path(source).expanduser()
    if local.exists():
        target = quarantine / "source"
        shutil.copytree(local if local.is_dir() else local.parent, target, symlinks=True)
        return target
    repo, branch, subfolder = github_source(source)
    target = quarantine / "clone"
    command = ["git", "clone", "--depth", "1", "--quiet", *(["--branch", branch] if branch else []), repo, str(target)]
    # No credential prompts and no hooks or filters from the downloaded repository.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=300, env=env, stdin=subprocess.DEVNULL)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        raise SkillRefused(f"Could not download {repo}.") from None
    shutil.rmtree(target / ".git", ignore_errors=True)
    folder = (target / subfolder).resolve()
    if not folder.is_relative_to(target.resolve()) or not folder.is_dir():
        raise SkillRefused(f"{subfolder} is not a folder in that repository.")
    return folder


def skill_folders(folder):
    """The folder itself if it holds SKILL.md, else its subfolders that do (one level)."""
    if (folder / "SKILL.md").is_file():
        return [folder]
    found = sorted(path.parent for path in folder.glob("*/SKILL.md"))
    if not found:
        found = sorted(path.parent for path in folder.glob("skills/*/SKILL.md"))
    return found


def check_shape(folder):
    """Refuse links, oversized folders and names that cannot be a skill."""
    if not NAME.fullmatch(folder.name):
        raise SkillRefused(f"{folder.name}: a skill folder name uses letters, digits, '.', '_' or '-'.")
    files, size = 0, 0
    for path in folder.rglob("*"):
        if path.is_symlink():
            raise SkillRefused(f"{folder.name}: contains a link ({path.relative_to(folder)}); links are not installed.")
        if path.is_file():
            files += 1
            size += path.stat().st_size
    if files > MAX_FILES or size > MAX_BYTES:
        raise SkillRefused(f"{folder.name}: too large ({files} files, {size // 1024} KB).")
    text = (folder / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    if not front_matter(text).get("description"):
        raise SkillRefused(f"{folder.name}: SKILL.md has no description in its front matter, so it cannot be indexed.")


def verdict(report):
    """Score, recommendation, completeness and the top findings from a SkillSpector JSON report."""
    assessment = report.get("risk_assessment") if isinstance(report.get("risk_assessment"), dict) else {}
    issues = [item for item in report.get("issues") or [] if isinstance(item, dict)]
    completeness = report.get("analysis_completeness") if isinstance(report.get("analysis_completeness"), dict) else {}
    try:
        score = float(assessment.get("score"))
    except (TypeError, ValueError):
        score = None
    top = []
    for item in issues[:10]:
        location = item.get("location") if isinstance(item.get("location"), dict) else {}
        top.append({"severity": item.get("severity"), "category": item.get("category"), "rule_id": item.get("id"),
                    "title": item.get("pattern"), "message": str(item.get("explanation") or "")[:200],
                    "evidence": str(item.get("finding") or "")[:120], "file": location.get("file"),
                    "line": location.get("start_line")})
    # A skill that names a file it does not ship (one it writes at runtime, say) makes the scan "partial" although
    # every bundled file was read. Any other gap (an unread file, a failed analyzer step) makes it untrusted.
    exceptions = [item for item in completeness.get("ledger_exceptions") or [] if isinstance(item, dict)]
    gaps = [item for item in exceptions if item.get("fatal") or item.get("reason_code") != "reference_missing"]
    complete = (report.get("execution_successful") is True and not gaps
                and not completeness.get("entirely_uninspected_files"))
    return {"score": score, "recommendation": assessment.get("recommendation"), "severity": assessment.get("severity"),
            "complete": complete, "missing_references": len(exceptions) - len(gaps), "findings": len(issues), "top": top}


def scan_command(folder):
    """SkillSpector's static analysis only: no model sees the skill. Dependency versions may be checked on OSV.dev."""
    return [scanner(), "scan", str(folder), "--no-llm", "--format", "json"]


def scan(folder):
    command = scan_command(folder)
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=SCAN_SECONDS, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise SkillRefused(f"{folder.name}: the scan did not finish in {SCAN_SECONDS} seconds.") from None
    start = done.stdout.find("{")
    try:
        report = json.loads(done.stdout[start:]) if start >= 0 else None
    except ValueError:
        report = None
    if done.returncode == 2 or report is None:
        raise SkillRefused(f"{folder.name}: SkillSpector could not scan it ({(done.stderr or done.stdout).strip()[-300:]}).")
    result = verdict(report)
    if result["score"] is None:
        raise SkillRefused(f"{folder.name}: the scan report has no risk score.")
    if not result["complete"]:
        raise SkillRefused(f"{folder.name}: the scan did not cover every file, so it is not trusted.")
    return result, report


def decide(result, accept_caution):
    score = result["score"]
    if score > CAUTION_SCORE:
        return False, f"risk {score:g}/100: do not install"
    if score > SAFE_SCORE and not accept_caution:
        return False, f"risk {score:g}/100: needs review; rerun with --accept-caution after reading the findings"
    return True, f"risk {score:g}/100"


def install(source, *, accept_caution=False, replace=False, scan_only=False, destination=None):
    """Fetch, check and scan every skill in ``source``; install those that pass. Returns one row per skill."""
    destination = Path(destination or user_skills())
    rows = []
    with TemporaryDirectory(prefix="novex-skill-") as quarantine:
        folders = skill_folders(fetch(source, Path(quarantine)))
        if not folders:
            raise SkillRefused("No SKILL.md found in that folder or its subfolders.")
        scan_command(folders[0])
        for folder in folders:
            row = {"skill": folder.name, "installed": False}
            try:
                check_shape(folder)
                target = destination / folder.name
                if target.exists() and not replace and not scan_only:
                    raise SkillRefused(f"{folder.name} is already installed; use --replace to update it.")
                result, report = scan(folder)
                row.update(result)
                allowed, reason = decide(result, accept_caution)
                row["reason"] = reason
                if allowed and not scan_only:
                    destination.mkdir(parents=True, exist_ok=True)
                    staging = destination / f".{folder.name}.installing"
                    shutil.rmtree(staging, ignore_errors=True)
                    shutil.copytree(folder, staging)
                    record = {"source": source, "scanned_at": datetime.now(timezone.utc).isoformat(), **result}
                    (staging / ".skillspector.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
                    if target.exists():
                        shutil.rmtree(target)
                    staging.rename(target)
                    row["installed"] = True
            except SkillRefused as exc:
                row["reason"] = str(exc)
            rows.append(row)
    return rows


def remove(name, destination=None):
    folder = Path(destination or user_skills()) / name
    if not NAME.fullmatch(name) or not (folder / "SKILL.md").is_file():
        raise SkillRefused(f"No installed skill named {name}.")
    shutil.rmtree(folder)
