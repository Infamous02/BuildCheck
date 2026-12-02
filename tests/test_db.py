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


def test_save_get_and_list_builds(conn):
    from engine.checker import check, summary
    from engine.repository import get_build, list_builds, load_saved_build, save_build
    ids = dict(cpu=1, board=1, kit=1, kit_qty=2, gpu=None, case=1, psu=2, cooler=None)
    new_id = save_build(conn, "Test build", ids)
    saved = get_build(conn, new_id)
    assert saved["name"] == "Test build" and saved["created_at"] is not None
    assert {k: saved[k] for k in ids} == ids
    assert list_builds(conn)[0]["id"] == new_id                 # newest first
    assert summary(check(load_saved_build(conn, new_id))) in ("PASS", "WARN")
    assert get_build(conn, 99999) is None
