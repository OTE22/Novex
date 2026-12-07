"""Hold one database-scoped dispatcher lease through startup recovery and shutdown."""
from contextlib import contextmanager
import sqlite3


@contextmanager
def dispatcher_lease(path):
    if str(path).startswith(("postgres://", "postgresql://")):
        import psycopg

        with psycopg.connect(path, autocommit=True, connect_timeout=5) as db:
            locked, = db.execute("SELECT pg_try_advisory_lock(496417734)").fetchone()
            if not locked:
                raise RuntimeError("This database already has an active dispatcher.")
            yield lambda: db.execute("SELECT 1").fetchone()
        return

    # SQLite releases process locks on exit, including after an unclean shutdown.
    db = sqlite3.connect(str(path) + ".dispatcher", timeout=0, isolation_level=None)
    try:
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("Cannot acquire the database dispatcher lease.") from exc
        yield lambda: None
    finally:
        db.close()
