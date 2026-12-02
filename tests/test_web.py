"""Smoke tests for the web app (web/app.py) using FastAPI's TestClient.

Skipped unless TEST_DATABASE_URL is set. The module reloads every table in that
database (seed + demo builds), so never point it at real data.
"""
import os
import re
from pathlib import Path

import pytest

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="set TEST_DATABASE_URL to run")

# Ids refer to db/seed/*.csv: Core Ultra 9 285K, Gigabyte Z890 EAGLE WIFI7, Corsair DDR5-6400, RTX 5080 FE,
# Corsair 4000D Airflow, RM850x, Liquid Freezer III Pro 360.
GOOD = dict(cpu=1, board=1, kit=2, kit_qty=1, gpu=2, case=4, psu=1, cooler=3)
WRONG_SOCKET = {**GOOD, "cpu": 3}                         # Ryzen 7 9800X3D (AM5)


@pytest.fixture(scope="module")
def client():
    psycopg = pytest.importorskip("psycopg")
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from db.demo_seed import demo_seed
    from db.load_seed import load_seed
    from web.app import app, get_db

    url = os.environ["TEST_DATABASE_URL"]
    with psycopg.connect(url) as conn:
        load_seed(conn)
        demo_seed(conn)

    def test_db():
        with psycopg.connect(url) as conn:
            yield conn

    app.dependency_overrides[get_db] = test_db
    yield TestClient(app)
    app.dependency_overrides.clear()


def overall(html: str) -> str:
    return re.search(r'badge big (\w+)', html).group(1).upper()


def demo_id(client, prefix: str) -> str:
    return re.search(r'href="/builds/(\d+)">' + re.escape(prefix), client.get("/builds").text).group(1)


def test_builder_page_lists_only_approved_parts(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Build a PC" in r.text and "Gigabyte Z890 EAGLE WIFI7" in r.text
    assert not re.search(r"Ryzen 5 9600(?!X)", r.text)      # cpus id 6 is needs_review
    assert "Review <span class=\"count\">" in r.text


def test_check_known_good_build(client):
    r = client.post("/check", data=GOOD)
    assert r.status_code == 200 and overall(r.text) == "PASS"
    assert "Show all checks" in r.text and "gig_z890.pdf p.7" in r.text      # board socket cited from the manual


def test_check_known_fail_build(client):
    r = client.post("/check", data=WRONG_SOCKET)
    assert r.status_code == 200 and overall(r.text) == "FAIL"
    assert "CPU socket AM5 does not match board socket LGA1851" in r.text
    assert r.text.index("R01") < r.text.index("Show all checks")      # FAIL sorted above the toggle


def test_check_partial_selection_prompts_instead_of_erroring(client):
    r = client.post("/check", data={"cpu": "1", "kit_qty": "1"})
    assert r.status_code == 200
    assert "Select a CPU, motherboard, RAM, case and PSU to run checks" in r.text
    assert "$549.99" in r.text                                 # running total of what's picked


def test_saved_builds_list_and_reopen(client):
    r = client.get("/builds")
    assert r.status_code == 200
    for name in ("Demo 1", "Demo 2", "Demo 3", "Demo 4", "Demo 5", "Demo 6", "Demo 7"):
        assert name in r.text
    page = client.get(f"/builds/{demo_id(client, 'Demo 3')}")
    assert page.status_code == 200 and 'selected' in page.text and "AM5 CPU on an LGA1851 board" in page.text


def test_save_build_redirects_to_it(client):
    r = client.post("/builds", data={**GOOD, "name": "Saved from test"}, follow_redirects=False)
    assert r.status_code == 303 and re.fullmatch(r"/builds/\d+", r.headers["location"])
    assert "Saved from test" in client.get(r.headers["location"]).text


def test_quote_page(client):
    r = client.get(f"/builds/{demo_id(client, 'Demo 1')}/quote")
    assert r.status_code == 200
    for text in ("Twin Creek Digital", "Parts subtotal", "Build labor", "Sales tax (7.25%, parts only)",
                 "Ready to order", "Prices subject to change; quote valid for 7 days.",
                 "Technician build sheet", "Verify POST"):
        assert text in r.text
    fail = client.get(f"/builds/{demo_id(client, 'Demo 4')}/quote")
    assert "Not buildable: resolve issues before ordering." in fail.text


def test_unsaved_quote_from_builder_form(client):
    r = client.post("/quote", data={**GOOD, "cooler": "4", "name": "Walk-in"})
    assert r.status_code == 200 and "Walk-in" in r.text and "price needed" in r.text


def test_review_list_and_detail(client):
    r = client.get("/review")
    assert r.status_code == 200 and "/review/cpus/6" in r.text and "/review/board_cpu_support/3-6" in r.text
    d = client.get("/review/cpus/6")
    assert d.status_code == 200 and 'name="socket"' in d.text and "Approve" in d.text


def test_extracted_board_review_approve_and_cite(client):
    """The demo loop: load extraction -> review with evidence -> approve -> builder cites the page."""
    import psycopg
    from db.load_extracted import load_file
    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as conn:
        load_file(conn, Path("data/staged/msi_board.json"))
        conn.commit()
        board_id = conn.execute("SELECT id FROM motherboards WHERE source_url = 'X870E.pdf'").fetchone()[0]

    page = client.get(f"/review/motherboards/{board_id}")
    assert "notes-box" in page.text and "socket AM5" in page.text           # notes + evidence quote

    form = dict(re.findall(r'name="(\w+)" value="([^"]*)"', page.text))
    bad = client.post(f"/review/motherboards/{board_id}", data={**form, "mem_slots": "four", "action": "approve"})
    assert bad.status_code == 422 and "must be a whole number" in bad.text

    client.post(f"/review/motherboards/{board_id}/cpu_support", data={"cpu_id": "3", "min_bios": ""})
    ok = client.post(f"/review/motherboards/{board_id}",
                     data={**form, "shipped_bios": "7E47v1A2", "bios_flashback": "true", "action": "approve"},
                     follow_redirects=False)
    assert ok.status_code == 303

    r = client.post("/check", data={**GOOD, "cpu": 3, "board": board_id})
    assert overall(r.text) in ("PASS", "WARN")
    assert "X870E.pdf p.17" in r.text                                       # source page cited


def test_missing_records_get_friendly_404(client):
    for url in ("/builds/99999", "/builds/99999/quote", "/review/cpus/99999", "/review/nope/1"):
        r = client.get(url)
        assert r.status_code == 404 and "Traceback" not in r.text and "Back to the builder" in r.text


def test_database_down_shows_error_page(client):
    from web.app import DatabaseUnavailable, app, get_db

    def down():
        raise DatabaseUnavailable("Could not connect to Postgres: connection refused")
        yield

    saved = app.dependency_overrides[get_db]
    app.dependency_overrides[get_db] = down
    try:
        r = client.get("/")
    finally:
        app.dependency_overrides[get_db] = saved
    assert r.status_code == 503 and "Database unavailable" in r.text and "Traceback" not in r.text
