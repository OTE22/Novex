"""Forward-only schema migrations: applied once, in order, and refused when the database is newer."""
import sqlite3

import pytest

from voice_agent.infrastructure.persistence import migrations
from voice_agent.infrastructure.persistence.sessions import SessionStore


def database():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE notes (id TEXT PRIMARY KEY)")
    return db


def test_a_new_store_records_the_baseline_and_reopening_applies_nothing(tmp_path):
    store = SessionStore(tmp_path / "db.sqlite3")
    assert store.schema() == {"version": 1, "latest": 1, "pending": []}
    store.close()
    again = SessionStore(tmp_path / "db.sqlite3")
    assert again.schema()["version"] == 1
    again.close()


def test_missing_migrations_run_in_order_once_and_a_rerun_column_add_is_safe():
    db = database()
    calls = []
    plan = (*migrations.MIGRATIONS,
            (2, "notes get a title", lambda d: (calls.append(2), migrations.add_column(d, "notes", "title", "TEXT"))),
            (3, "title index", lambda d: (calls.append(3), d.execute("CREATE INDEX notes_title ON notes(title)"))))
    assert migrations.migrate(db, plan) == [1, 2, 3]
    assert migrations.migrate(db, plan) == []
    assert calls == [2, 3]
    assert "title" in migrations.columns(db, "notes")
    # A migration interrupted after its change but before its record can run again.
    migrations.add_column(db, "notes", "title", "TEXT")
    assert migrations.status(db, plan) == {"version": 3, "latest": 3, "pending": []}


def test_a_database_from_a_newer_version_is_refused():
    db = database()
    migrations.migrate(db, (*migrations.MIGRATIONS, (2, "future", None)))
    with pytest.raises(RuntimeError, match="newer Novex"):
        migrations.migrate(db)


def test_misnumbered_migrations_are_refused():
    with pytest.raises(RuntimeError, match="numbered"):
        migrations.migrate(database(), ((1, "a", None), (3, "skips two", None)))


@pytest.mark.skipif(not __import__("os").environ.get("HARNESS_TEST_PG"), reason="requires PostgreSQL")
def test_postgres_records_the_baseline_and_adds_a_column_once():
    import os
    from uuid import uuid4
    from voice_agent.infrastructure.persistence.storage import connection
    url = os.environ["HARNESS_TEST_PG"]
    store = SessionStore(url)
    assert store.schema()["version"] == 1
    table = "migration_probe_" + uuid4().hex[:8]
    plan = (*migrations.MIGRATIONS, (2, "probe column", lambda d: migrations.add_column(d, table, "title", "TEXT")))
    with connection(url, write=True) as db:
        db.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY)")
        db.execute("DELETE FROM schema_migrations WHERE version > 1")
        assert migrations.migrate(db, plan) == [2]
        assert migrations.migrate(db, plan) == []
        assert "title" in migrations.columns(db, table)
        db.execute("DELETE FROM schema_migrations WHERE version = 2")
        db.execute(f"DROP TABLE {table}")
