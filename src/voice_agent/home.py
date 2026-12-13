"""The Novex home folder: settings, data and skills shared by every project on this computer."""
from hashlib import sha256
import os
from pathlib import Path
import re

from dotenv import dotenv_values


def novex_home():
    """``NOVEX_HOME`` or ``~/.novex``. Holds ``.env``, ``config.json``, ``data/`` and ``skills/``."""
    return Path(os.environ.get("NOVEX_HOME") or Path.home() / ".novex").expanduser().resolve()


def user_skills():
    """The skills folder every profile loads in addition to its own ``skills_dir``."""
    return novex_home() / "skills"


def project_home(folder, home=None):
    """Key private knowledge to the canonical local folder, never to a project-controlled ID."""
    canonical = os.path.normcase(str(Path(folder).resolve()))
    slug = re.sub(r"[^a-z0-9_-]+", "-", Path(canonical).name.casefold()).strip("-")[:40] or "root"
    key = sha256(os.fsencode(canonical)).hexdigest()[:24]
    return (home or novex_home()) / "projects" / f"{slug}-{key}"


def prepare_home(home):
    """Create the standard private layout without replacing configuration or initializing a checkout."""
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("data", "credentials", "logs", "sessions", "evaluations", "memory", "projects", "skills", "wiki"):
        path = home / name
        if path.resolve() != path:
            raise ValueError(f"Novex home directory must not redirect through links: {name}")
        path.mkdir(mode=0o700, exist_ok=True)


def service_environment(home):
    """Home settings with explicit process overrides. Never read an arbitrary launch folder's .env."""
    env = {k: v for k, v in dotenv_values(home / ".env", interpolate=False).items() if v is not None}
    for key, default in (("VOICE_AGENT_DATA", "data"), ("VOICE_AGENT_CONFIG", "config.json")):
        value = env.get(key)
        if value or key == "VOICE_AGENT_DATA" or (home / default).is_file():
            env[key] = str(home / Path(value or default).expanduser())
    env.update(os.environ)
    env["NOVEX_HOME"] = str(home)
    for key in ("VOICE_AGENT_DATA", "VOICE_AGENT_CONFIG"):
        if env.get(key):
            env[key] = str(Path(env[key]).expanduser().resolve())
    return env
