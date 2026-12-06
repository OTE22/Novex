"""Transactional storage for a laptop SQLite database or a dedicated PostgreSQL database."""
from contextlib import contextmanager
import sqlite3


class PostgresConnection:
    """Adapts the store's static parameterized statements to psycopg's parameter syntax."""

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        return self.raw.execute(sql.replace("?", "%s"), params)

    def executescript(self, sql):
        for statement in sql.split(";"):
            if statement.strip():
                self.raw.execute(statement)


@contextmanager
def connection(path, *, write=False):
    if isinstance(path, str) and path.startswith(("postgresql://", "postgres://")):
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(path, row_factory=dict_row, connect_timeout=5) as db:
            if write:
                # Serialize receipt checks and state transitions. Network calls run outside this transaction.
                db.execute("SELECT pg_advisory_xact_lock(496417733)")
            yield PostgresConnection(db)
        return
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        if write:
            db.commit()
    finally:
        db.close()
