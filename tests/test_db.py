"""Database tests: migrations, settings, saved builds, review queue.

Skipped unless TEST_DATABASE_URL is set. Each test drops and reloads every table in
that database, so never point it at real data.
"""
import os

import pytest

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="set TEST_DATABASE_URL to run")


@pytest.fixture
def conn():
    psycopg = pytest.importorskip("psycopg")
    from db.load_seed import load_seed
    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c:
        load_seed(c)
        yield c


def test_fresh_schema_has_every_migration(conn):
    from db.migrate import migrate
    assert migrate(conn) == []


def test_migrations_are_safe_to_rerun_on_existing_tables(conn):
    from db.migrate import migrate, migration_files
    conn.execute("DELETE FROM schema_migrations")
    conn.commit()
    assert migrate(conn) == [p.stem for p in migration_files()]
    assert migrate(conn) == []


def test_settings_and_prices_loaded(conn):
    from engine.repository import get_part, get_settings
    s = get_settings(conn)
    assert s["business_name"] == "Twin Creek Digital" and s["quote_valid_days"] == "7"
    assert str(get_part(conn, "cpus", 1).price_usd) == "400.00"
    assert get_part(conn, "coolers", 4).price_usd is None
