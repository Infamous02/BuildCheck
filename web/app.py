"""BuildCheck web app: builder, saved builds, quotes and the review queue.

    py -m uvicorn web.app:app --reload        then open http://127.0.0.1:8000

The web layer only gathers form input and renders templates. Compatibility comes from
engine.checker, quotes from engine.quote, checklists from engine.checklist and
citations from engine.sources: the same code the CLI uses.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote as urlquote
from urllib.parse import urlsplit

import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from psycopg import sql

from db import review
from db.connection import get_conn
from engine.checker import check, summary
from engine.checklist import checklist
from engine.quote import build_quote
from engine.repository import (PartNotApproved, build_part_ids, get_build, get_settings, list_builds,
                               list_options, load_build, save_build, set_review_status)
from engine.rules import FAIL, PASS, SKIP, WARN
from engine.sources import rule_sources

WEB_DIR = Path(__file__).resolve().parent
MANUALS_DIR = WEB_DIR.parent / "data" / "raw"      # local manufacturer PDFs, served for citations

app = FastAPI(title="BuildCheck")
app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
if MANUALS_DIR.is_dir():
    app.mount("/manuals", StaticFiles(directory=MANUALS_DIR), name="manuals")
templates = Jinja2Templates(directory=WEB_DIR / "templates")

# form field -> part table, in dropdown order
PICKERS = {"cpu": "cpus", "board": "motherboards", "kit": "memory_kits", "gpu": "gpus",
           "case": "cases", "psu": "psus", "cooler": "coolers"}
LABELS = {"cpu": "CPU", "board": "Motherboard", "kit": "RAM kit", "gpu": "GPU", "case": "Case",
          "psu": "PSU", "cooler": "Cooler"}
OPTIONAL = {"gpu": "None (integrated graphics)", "cooler": "Stock / None"}
REQUIRED = ("cpu", "board", "kit", "case", "psu")
STATUS_ORDER = {FAIL: 0, WARN: 1, PASS: 2, SKIP: 3}


# ---------------------------------------------------------------- template helpers

def usd(value) -> str:
    return "" if value is None else f"${Decimal(value):,.2f}"


def doc_url(document: str | None, page: int | None = None) -> str | None:
    """Link for a source document: the URL itself, or the local copy in data/raw/."""
    if not document:
        return None
    anchor = f"#page={page}" if page else ""
    if document.startswith(("http://", "https://")):
        return document + anchor
    if (MANUALS_DIR / document).is_file():
        return f"/manuals/{urlquote(document)}{anchor}"
    return None


def short_doc(document: str | None) -> str:
    """Display name for a source: a URL's host, or the file name (long ones shortened in the middle)."""
    if not document:
        return ""
    if document.startswith(("http://", "https://")):
        return urlsplit(document).netloc.removeprefix("www.")
    return document if len(document) <= 36 else document[:14] + "…" + document[-20:]


templates.env.filters["usd"] = usd
templates.env.filters["short_doc"] = short_doc
templates.env.globals["doc_url"] = doc_url
templates.env.globals["LABELS"] = LABELS


def nav_review_count(conn) -> int:
    return review.count_needs_review(conn)


def render(request: Request, conn, name: str, status_code: int = 200, **ctx) -> HTMLResponse:
    if conn is not None:
        ctx.setdefault("review_count", nav_review_count(conn))
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def error_page(request: Request, conn, status_code: int, title: str, message: str, hint: str | None = None):
    return render(request, conn, "error.html", status_code=status_code, title=title, message=message, hint=hint)


# ---------------------------------------------------------------- database + errors

class DatabaseUnavailable(Exception):
    pass


def get_db():
    try:
        conn = get_conn()
    except SystemExit as e:                       # DATABASE_URL not set
        raise DatabaseUnavailable(str(e))
    except psycopg.OperationalError as e:
        raise DatabaseUnavailable(f"Could not connect to Postgres: {e}")
    try:
        yield conn
    finally:
        conn.close()


@app.exception_handler(DatabaseUnavailable)
async def _db_unavailable(request: Request, exc: DatabaseUnavailable):
    return error_page(request, None, 503, "Database unavailable", str(exc),
                      "Check that PostgreSQL is running and DATABASE_URL in .env is correct.")


@app.exception_handler(psycopg.Error)
async def _db_error(request: Request, exc: psycopg.Error):
    first_line = (str(exc).splitlines() or [""])[0]
    return error_page(request, None, 500, "Database error", f"{type(exc).__name__}: {first_line}",
                      "If a column or table is missing, run `py -m db.migrate`.")


# ---------------------------------------------------------------- builder

def parse_selection(form) -> dict:
    """Form fields -> load_build() keyword arguments. Blank selects become None."""
    sel: dict = {}
    for name in PICKERS:
        raw = str(form.get(name) or "").strip()
        sel[name] = int(raw) if raw.isdigit() else None
    qty = str(form.get("kit_qty") or "1").strip()
    sel["kit_qty"] = min(max(int(qty), 1), 4) if qty.isdigit() else 1
    return sel


def selection_total(conn, sel: dict) -> Decimal:
    """Price of whatever is picked so far (partial builds included)."""
    total = Decimal(0)
    for name, table in PICKERS.items():
        if sel.get(name) is None:
            continue
        row = conn.execute(sql.SQL("SELECT price_usd FROM {} WHERE id = %s").format(sql.Identifier(table)),
                           (sel[name],)).fetchone()
        if row and row[0] is not None:
            total += row[0] * (sel["kit_qty"] if name == "kit" else 1)
    return total


def evaluate(conn, sel: dict) -> dict:
    """Run the engine on a selection: everything the results partial and the quote page need."""
    missing = [LABELS[n] for n in REQUIRED if sel.get(n) is None]
    if missing:
        return {"missing": missing, "running_total": selection_total(conn, sel)}
    try:
        build = load_build(conn, **sel)
    except PartNotApproved as e:
        return {"error": str(e), "running_total": selection_total(conn, sel)}
    results = check(build)
    rows = sorted(((r, rule_sources(build, r)) for r in results), key=lambda rs: STATUS_ORDER[rs[0].status])
    quote = build_quote(build, results, get_settings(conn))
    return {
        "build": build,
        "results": results,
        "overall": summary(results),
        "rows": rows,
        "problems": [rs for rs in rows if rs[0].status in (FAIL, WARN)],
        "others": [rs for rs in rows if rs[0].status in (PASS, SKIP)],
        "quote": quote,
        "running_total": quote.parts_subtotal,
        "checklist": checklist(build, results),
    }


def builder_page(request: Request, conn, sel: dict | None = None, build_name: str = "", saved_id=None):
    options = {name: list_options(conn, table) for name, table in PICKERS.items()}
    return render(request, conn, "builder.html", options=options, optional=OPTIONAL,
                  sel=sel or {"kit_qty": 1}, build_name=build_name, saved_id=saved_id)


@app.get("/", response_class=HTMLResponse)
def builder(request: Request, conn=Depends(get_db)):
    return builder_page(request, conn)


@app.post("/check", response_class=HTMLResponse)
async def check_build(request: Request, conn=Depends(get_db)):
    sel = parse_selection(await request.form())
    return render(request, conn, "_results.html", **evaluate(conn, sel))


@app.post("/builds")
async def create_build(request: Request, conn=Depends(get_db)):
    form = await request.form()
    sel = parse_selection(form)
    name = str(form.get("name") or "").strip() or "Untitled build"
    missing = [LABELS[n] for n in REQUIRED if sel[n] is None]
    if missing:
        return error_page(request, conn, 400, "Can't save yet", "Select a " + ", ".join(missing) + " first.")
    build_id = save_build(conn, name, sel)
    return RedirectResponse(f"/builds/{build_id}", status_code=303)


@app.get("/builds/{build_id}", response_class=HTMLResponse)
def open_build(request: Request, build_id: int, conn=Depends(get_db)):
    saved = get_build(conn, build_id)
    if saved is None:
        return error_page(request, conn, 404, "Build not found", f"There is no saved build with id {build_id}.")
    return builder_page(request, conn, sel=build_part_ids(saved), build_name=saved["name"] or "", saved_id=build_id)


@app.get("/builds", response_class=HTMLResponse)
def builds(request: Request, conn=Depends(get_db)):
    rows = []
    for saved in list_builds(conn):
        result = evaluate(conn, build_part_ids(saved))
        rows.append({**saved, "overall": result.get("overall"),
                     "total": result["quote"].total if "quote" in result else None,
                     "problem": result.get("error") or ("missing " + ", ".join(result.get("missing", [])))})
    return render(request, conn, "builds.html", builds=rows)


# ---------------------------------------------------------------- quote + technician sheet

def quote_page(request: Request, conn, sel: dict, build_name: str, saved_id: int | None = None):
    result = evaluate(conn, sel)
    if "missing" in result:
        return error_page(request, conn, 400, "Can't quote yet",
                          "Select a " + ", ".join(result["missing"]) + " to make a quote.")
    if "error" in result:
        return error_page(request, conn, 400, "Can't quote this build", result["error"])
    settings = get_settings(conn)
    tax_pct = f"{Decimal(settings.get('tax_rate', '0')) * 100:.2f}".rstrip("0").rstrip(".") + "%"
    return render(request, conn, "quote.html", **result, settings=settings, tax_pct=tax_pct,
                  build_name=build_name, saved_id=saved_id, today=date.today())


@app.post("/quote", response_class=HTMLResponse)
async def quote_unsaved(request: Request, conn=Depends(get_db)):
    form = await request.form()
    return quote_page(request, conn, parse_selection(form), str(form.get("name") or "").strip() or "Unsaved build")


@app.get("/builds/{build_id}/quote", response_class=HTMLResponse)
def quote_saved(request: Request, build_id: int, conn=Depends(get_db)):
    saved = get_build(conn, build_id)
    if saved is None:
        return error_page(request, conn, 404, "Build not found", f"There is no saved build with id {build_id}.")
    return quote_page(request, conn, build_part_ids(saved), saved["name"] or "Untitled build", build_id)


# ---------------------------------------------------------------- review queue

@app.get("/review", response_class=HTMLResponse)
def review_list(request: Request, conn=Depends(get_db)):
    return render(request, conn, "review_list.html", items=review.list_needs_review(conn))


def load_review_record(request: Request, conn, table: str, key: str):
    """(id, record) or an error response."""
    try:
        rid = review.parse_key(table, key)
    except ValueError:
        return None, error_page(request, conn, 404, "Not found", f"No reviewable record {table}/{key}.")
    record = review.get_record(conn, table, rid)
    if record is None:
        return None, error_page(request, conn, 404, "Not found", f"{table} {key} does not exist.")
    return rid, record


def review_page(request: Request, conn, table: str, key: str, record: dict, values: dict | None = None,
                errors: dict | None = None, message: str | None = None, status_code: int = 200):
    cols = review.columns(conn, table)
    evidence = record.get("evidence") or {}
    ctx = dict(table=table, key=key, record=record, cols=cols, errors=errors or {}, message=message,
               values=values or {c.name: review.display_value(record.get(c.name)) for c in cols},
               evidence=evidence, extracted=bool(evidence),
               notes=[n for n in (record.get("extraction_notes") or "").splitlines() if n.strip()],
               choices={col: opts for (t, col), opts in review.CHOICES.items() if t == table})
    if table == "motherboards":
        ctx["support"] = review.cpu_support_rows(conn, record["id"])
        ctx["cpus"] = list_options(conn, "cpus")
    return render(request, conn, "review_detail.html", status_code=status_code, **ctx)


@app.get("/review/{table}/{key}", response_class=HTMLResponse)
def review_detail(request: Request, table: str, key: str, conn=Depends(get_db)):
    rid, record = load_review_record(request, conn, table, key)
    if rid is None:
        return record
    return review_page(request, conn, table, key, record)


@app.post("/review/{table}/{key}", response_class=HTMLResponse)
async def review_submit(request: Request, table: str, key: str, conn=Depends(get_db)):
    rid, record = load_review_record(request, conn, table, key)
    if rid is None:
        return record
    form = await request.form()
    action = form.get("action")
    if action == "reject":
        set_review_status(conn, table, rid, "rejected")
        return RedirectResponse("/review", status_code=303)
    cols = review.columns(conn, table)
    values, errors = review.clean_form(table, cols, form)
    if errors:
        return review_page(request, conn, table, key, record, errors=errors, status_code=422,
                           values={c.name: str(form.get(c.name) or "") for c in cols})
    review.update_record(conn, table, rid, values)
    if action == "approve":
        set_review_status(conn, table, rid, "approved")
        return RedirectResponse("/review", status_code=303)
    return review_page(request, conn, table, key, review.get_record(conn, table, rid),
                       message="Edits saved. The record is still waiting for review.")


@app.post("/review/motherboards/{board_id}/cpu_support")
async def review_add_cpu_support(request: Request, board_id: int, conn=Depends(get_db)):
    form = await request.form()
    board = review.get_record(conn, "motherboards", board_id)
    cpu_id = str(form.get("cpu_id") or "")
    if board is None or not cpu_id.isdigit():
        return error_page(request, conn, 400, "Can't add CPU support", "Pick a CPU for an existing board.")
    review.add_cpu_support(conn, board_id, int(cpu_id), str(form.get("min_bios") or "").strip(), board["source_url"])
    return RedirectResponse(f"/review/motherboards/{board_id}", status_code=303)
