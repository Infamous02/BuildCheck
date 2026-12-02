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


def test_review_queue_lists_parts_and_join_rows(conn):
    from db.review import count_needs_review, list_needs_review
    items = {(i["table"], i["key"]) for i in list_needs_review(conn)}
    assert {("cpus", "6"), ("board_cpu_support", "3-6")} <= items
    assert count_needs_review(conn) == len(items)


def test_set_review_status_handles_join_tables(conn):
    from db.review import get_record
    from engine.repository import set_review_status
    assert set_review_status(conn, "board_cpu_support", (3, 6), "approved")[0] == "3-6"
    assert get_record(conn, "board_cpu_support", (3, 6))["review_status"] == "approved"
    assert set_review_status(conn, "board_qvl", (99, 99), "approved") is None


def test_review_form_values_are_normalized_and_validated(conn):
    from db.review import clean_form, columns
    cols = columns(conn, "motherboards")
    assert "id" not in {c.name for c in cols} and "evidence" not in {c.name for c in cols}
    values, errors = clean_form("motherboards", cols, {"brand": "MSI", "model": "X", "socket": "Socket AM5",
                                                       "form_factor": "Micro-ATX", "mem_slots": "4",
                                                       "max_mem_speed": "DDR5-7200", "bios_flashback": "true",
                                                       "price_usd": "$279.99"})
    assert errors == {}
    assert (values["socket"], values["form_factor"], values["mem_slots"], values["max_mem_speed"]) == \
        ("AM5", "mATX", 4, 7200)
    assert values["bios_flashback"] is True and str(values["price_usd"]) == "279.99"
    _, errors = clean_form("motherboards", cols, {"brand": "", "model": "X", "socket": "Slot 1", "mem_slots": "four"})
    assert set(errors) == {"brand", "socket", "mem_slots"}


def test_loaded_extraction_keeps_notes_and_evidence(conn, tmp_path):
    import json
    from pathlib import Path
    from db.load_extracted import load_file
    from db.review import get_record
    staged = json.loads(Path("data/staged/msi_board.json").read_text(encoding="utf-8"))
    staged["notes"] = [{"text": "Supports CUDIMM in bypass mode only", "page": 17,
                        "evidence": "Supports CUDIMM, Clock Driver bypass mode only"}]
    path = tmp_path / "msi.json"
    path.write_text(json.dumps(staged), encoding="utf-8")
    load_file(conn, path)
    conn.commit()
    board_id = conn.execute("SELECT id FROM motherboards WHERE source_url = 'X870E.pdf'").fetchone()[0]
    rec = get_record(conn, "motherboards", board_id)
    assert rec["review_status"] == "needs_review"
    assert rec["extraction_notes"].splitlines()[0].startswith("NOTE p.17: Supports CUDIMM")
    assert "max_memory_speed_mts: not found" in rec["extraction_notes"]
    assert rec["evidence"]["socket"] == {"page": 17, "evidence": "socket AM5", "confidence": 1.0}
