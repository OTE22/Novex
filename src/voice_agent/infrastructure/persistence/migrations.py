"""Versioned, forward-only schema changes for the session database (SQLite or PostgreSQL).

The tables themselves are created with ``CREATE TABLE IF NOT EXISTS`` at startup; that is version 1, the
baseline. Every later change to an existing table (a new column, index or data fix) is appended to
``MIGRATIONS`` with the next version number and is never edited afterwards. Each database records the
versions it has applied in ``schema_migrations``, so an upgrade applies only what is missing, in order, inside
the startup transaction. A database written by a newer Novex is refused rather than silently misread."""
from time import time

from voice_agent.infrastructure.persistence.storage import PostgresConnection

TABLE = """CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied DOUBLE PRECISION NOT NULL)"""


def dialect(db):
    """'postgres' for a PostgreSQL connection, else 'sqlite'."""
    return "postgres" if isinstance(db, PostgresConnection) else "sqlite"


def columns(db, table):
    """The column names of a table in either database."""
    if dialect(db) == "postgres":
        rows = db.execute("SELECT column_name AS name FROM information_schema.columns WHERE table_name=?",
                          (table,)).fetchall()
    else:
        rows = db.execute(f"PRAGMA table_info({table})").fetchall()
    return {row["name"] for row in rows}


def add_column(db, table, column, definition):
    """Add a column unless it exists, so a migration interrupted before its record can run again."""
    if column not in columns(db, table):
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


# (version, name, change(db) or None). Append only; never renumber, edit or remove an entry.
MIGRATIONS = (
    (1, "baseline: the tables created at startup", None),
)


def latest(migrations=MIGRATIONS):
    return max(version for version, _, _ in migrations)


def applied(db):
    """The versions recorded in this database, oldest first."""
    db.execute(TABLE)
    return [row["version"] for row in db.execute("SELECT version FROM schema_migrations ORDER BY version")]


def migrate(db, migrations=MIGRATIONS):
    """Apply the missing migrations in order inside the caller's write transaction; returns the new versions."""
    numbers = [version for version, _, _ in migrations]
    if numbers != list(range(1, len(numbers) + 1)):
        raise RuntimeError("Schema migrations must be numbered 1, 2, 3 and so on, in order.")
    done = applied(db)
    if done and done[-1] > numbers[-1]:
        raise RuntimeError(f"This database uses schema version {done[-1]}, written by a newer Novex "
                           f"(this one knows up to {numbers[-1]}). Upgrade Novex before opening it.")
    new = []
    for version, name, change in migrations:
        if version in done:
            continue
        if change:
            change(db)
        db.execute("INSERT INTO schema_migrations VALUES (?,?,?)", (version, name, time()))
        new.append(version)
    return new


def status(db, migrations=MIGRATIONS):
    """Applied and pending versions, for `novex doctor`-style reports and the readiness check."""
    done = applied(db)
    return {"version": done[-1] if done else 0, "latest": latest(migrations),
            "pending": [version for version, _, _ in migrations if version not in done]}
