"""Prepare the Novex home and manage its skills without a running service."""
import json
from pathlib import Path
import secrets
import shutil

from voice_agent.home import novex_home, user_skills

ENV_TEMPLATE = """# Novex settings for this computer. Keep this file private.
VOICE_AGENT_TOKEN={token}
# Add the API key of the model provider you use, for example:
# OPENROUTER_API_KEY=
# NVIDIA_API_KEY=
"""
PROFILE = {"chat_file_browsing": True, "chat_file_editing": True, "skills_dir": "skills"}


def bundled_skills():
    """Skills shipped with Novex: the package copy when installed, the checkout's folder otherwise."""
    package = Path(__file__).resolve().parents[2] / "_skills"
    checkout = Path(__file__).resolve().parents[4] / "skills"
    return package if package.is_dir() else checkout


def init_home():
    """Create the home folder, a private token, a starter profile and the bundled skills. Never overwrites."""
    home = novex_home()
    created = []
    (home / "data").mkdir(parents=True, exist_ok=True)
    env = home / ".env"
    if not env.exists():
        env.write_text(ENV_TEMPLATE.format(token=secrets.token_urlsafe(32)), encoding="utf-8")
        try:
            env.chmod(0o600)
        except OSError:
            pass
        created.append(".env (with a new random VOICE_AGENT_TOKEN)")
    profile = home / "config.json"
    if not profile.exists():
        profile.write_text(json.dumps(PROFILE, indent=2) + "\n", encoding="utf-8")
        created.append("config.json")
    skills = user_skills()
    skills.mkdir(parents=True, exist_ok=True)
    source = bundled_skills()
    for folder in sorted(source.glob("*/SKILL.md")) if source.is_dir() else []:
        target = skills / folder.parent.name
        if not target.exists():
            shutil.copytree(folder.parent, target)
            created.append(f"skills/{folder.parent.name}")
    return home, created


PROJECT_SETTINGS = {"user_skills": True, "disable_skills": []}


def init_project(folder):
    """Create ``<folder>/.novex`` with an empty ``skills`` folder and default ``settings.json``. Never overwrites."""
    from voice_agent.application.harness.skill_manager import PROJECT_DIR
    root = Path(folder) / PROJECT_DIR
    created = []
    if not (root / "skills").is_dir():
        (root / "skills").mkdir(parents=True, exist_ok=True)
        created.append(f"{PROJECT_DIR}/skills")
    settings = root / "settings.json"
    if not settings.exists():
        settings.write_text(json.dumps(PROJECT_SETTINGS, indent=2) + "\n", encoding="utf-8")
        created.append(f"{PROJECT_DIR}/settings.json")
    return root, created


def project_skills(folder):
    from voice_agent.application.harness.skill_manager import PROJECT_DIR
    return Path(folder) / PROJECT_DIR / "skills"


def skills_command(args):
    """``novex skills add|scan|remove|path`` for the Novex home, or with ``--project`` for this folder's
    ``.novex/skills``; returns the process exit code."""
    from voice_agent.infrastructure.skill_install import SkillRefused, install, remove
    project = getattr(args, "project", False)
    destination = project_skills(Path.cwd()) if project else user_skills()
    if args.action == "path":
        print(destination)
        return 0
    if args.action is None:
        # novex skills --project: what this folder adds, read from disk without the service.
        from voice_agent.application.harness.skill_manager import project_settings
        names = sorted(path.parent.name for path in destination.glob("*/SKILL.md")) if destination.is_dir() else []
        print("\n".join(names) or f"No project skills in {destination}. Add one with: novex skills add SOURCE --project")
        error = project_settings(Path.cwd())["error"]
        if error:
            print(error)
        return 0
    if not args.source:
        print(f"Name a {'skill' if args.action == 'remove' else 'folder or GitHub URL'}.")
        return 2
    try:
        if args.action == "remove":
            remove(args.source, destination)
            print(f"Removed {args.source}.")
            return 0
        rows = install(args.source, accept_caution=args.accept_caution, replace=args.replace,
                       scan_only=args.action == "scan", destination=destination)
    except SkillRefused as exc:
        print(exc)
        return 1
    for row in rows:
        mark = "installed" if row["installed"] else ("scanned" if args.action == "scan" else "refused")
        print(f"{mark:9} {row['skill']}: {row.get('reason', '')}")
        for finding in row.get("top", [])[:5] if not row["installed"] else []:
            where = f" ({finding['file']}{':' + str(finding['line']) if finding.get('line') else ''})" if finding.get("file") else ""
            print(f"          - {finding.get('severity', '')} {finding.get('title') or finding.get('message') or finding.get('rule_id', '')}{where}")
    if args.action != "scan" and any(row["installed"] for row in rows):
        scope = " for chats that share this folder" if project else ""
        print(f"Installed in {destination}. They apply{scope} from the next message; no restart needed.")
    return 0 if all(row["installed"] or args.action == "scan" for row in rows) else 1
