"""Persist bounded job results so status remains available after a sandbox worker restart."""
import json
import sqlite3
from contextlib import closing


class JobJournal:
    """Records job acceptance and completion, and marks interrupted jobs for reconciliation."""

    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, result TEXT NOT NULL)")
            db.execute("UPDATE jobs SET result=? WHERE result=?",
                       (json.dumps({"status": "uncertain"}), json.dumps({"status": "running"})))

    def save(self, key, result):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO jobs VALUES (?,?) ON CONFLICT(id) DO UPDATE SET result=excluded.result",
                       (key, json.dumps(result)))
            db.execute("DELETE FROM jobs WHERE rowid IN "
                       "(SELECT rowid FROM jobs WHERE result<>? ORDER BY rowid DESC LIMIT -1 OFFSET 64)",
                       (json.dumps({"status": "running"}),))

    def get(self, key):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT result FROM jobs WHERE id=?", (key,)).fetchone()
            if row is None:
                raise ValueError("Unknown or expired sandbox job.")
            return json.loads(row[0])
