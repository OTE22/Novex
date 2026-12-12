"""The Novex home folder: settings, data and skills shared by every project on this computer."""
import os
from pathlib import Path


def novex_home():
    """``NOVEX_HOME`` or ``~/.novex``. Holds ``.env``, ``config.json``, ``data/`` and ``skills/``."""
    return Path(os.environ.get("NOVEX_HOME") or Path.home() / ".novex").expanduser()


def user_skills():
    """The skills folder every profile loads in addition to its own ``skills_dir``."""
    return novex_home() / "skills"
