"""Persist operator-selected terminal settings and prompt presets on the client."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from voice_agent.home import novex_home


def settings(group, name=None, value=None, *, remove=False):
    directory = Path(os.environ.get("VOICE_AGENT_CLIENT_DATA") or novex_home() / "memory")
    path = directory / "terminal.sqlite3"
    if value is None and not remove and not path.exists():
        return {}
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS settings (category TEXT, name TEXT, value TEXT, PRIMARY KEY(category,name))")
        if remove:
            db.execute("DELETE FROM settings WHERE category=? AND name=?", (group, name))
        elif value is not None:
            db.execute("INSERT INTO settings VALUES (?,?,?) ON CONFLICT(category,name) DO UPDATE SET value=excluded.value",
                       (group, name, value))
        return dict(db.execute("SELECT name,value FROM settings WHERE category=? ORDER BY name", (group,)))
