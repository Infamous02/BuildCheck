"""Review queue: list, edit and validate records waiting for a human (review_status = 'needs_review').

Approving and rejecting go through engine.repository.set_review_status, the same function
the CLI's `review` command uses. Submitted values are cleaned with the loader's
normalizers (db/load_seed.py NORMALIZERS), so a reviewer typing "lga 1851" or
"Micro-ATX" stores the canonical LGA1851 / mATX the rules expect.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from psycopg import sql
from psycopg.rows import dict_row

from db.load_seed import ARRAY_COLUMNS, NORMALIZERS
from engine.normalize import parse_pg_array
from engine.repository import JOIN_TABLES, PART_TABLES

REVIEW_TABLES = list(PART_TABLES) + list(JOIN_TABLES)
SYSTEM_COLUMNS = {"id", "review_status", "created_at", "extraction_notes", "evidence"}
REQUIRED = {"brand", "model"}
CHOICES = {("coolers", "cooler_type"): ("air", "aio")}
JOIN_OTHER = {"board_cpu_support": ("cpus", "CPU"), "board_qvl": ("memory_kits", "RAM kit")}


@dataclass
class Column:
    name: str
    data_type: str             # information_schema data_type: integer, text, boolean, numeric, ARRAY


# ---------------------------------------------------------------- keys

def parse_key(table: str, key: str):
    """URL key -> id. Part tables: '7' -> 7. Join tables: '3-6' -> (3, 6). ValueError if malformed."""
    if table not in REVIEW_TABLES:
        raise ValueError(f"unknown table {table!r}")
    if table in JOIN_TABLES:
        a, b = key.split("-")
        return int(a), int(b)
    return int(key)


def _where(table: str, key) -> tuple[sql.Composable, tuple]:
    if table in JOIN_TABLES:
        a, b = JOIN_TABLES[table]
        return sql.SQL("{} = %s AND {} = %s").format(sql.Identifier(a), sql.Identifier(b)), tuple(key)
    return sql.SQL("id = %s"), (key,)


# ---------------------------------------------------------------- queue

def list_needs_review(conn) -> list[dict]:
    """Every needs_review record across part and join tables, newest first.

    Each item: table, key (for the URL), label, source_url, created_at, notes (bool).
    """
    items: list[dict] = []
    with conn.cursor(row_factory=dict_row) as cur:
        for table in PART_TABLES:
            for r in cur.execute(sql.SQL("SELECT id, brand, model, source_url, created_at, extraction_notes "
                                         "FROM {} WHERE review_status = 'needs_review'")
                                 .format(sql.Identifier(table))).fetchall():
                items.append({"table": table, "key": str(r["id"]), "label": f"{r['brand']} {r['model']}",
                              "source_url": r["source_url"], "created_at": r["created_at"],
                              "notes": bool(r["extraction_notes"])})
        for table, (a, b) in JOIN_TABLES.items():
            other, other_label = JOIN_OTHER[table]
            q = sql.SQL("SELECT j.{a} AS a, j.{b} AS b, j.source_url, j.created_at, j.extraction_notes, "
                        "m.brand || ' ' || m.model AS board, o.brand || ' ' || o.model AS other "
                        "FROM {j} j JOIN motherboards m ON m.id = j.{a} JOIN {o} o ON o.id = j.{b} "
                        "WHERE j.review_status = 'needs_review'").format(
                a=sql.Identifier(a), b=sql.Identifier(b), j=sql.Identifier(table), o=sql.Identifier(other))
            for r in cur.execute(q).fetchall():
                items.append({"table": table, "key": f"{r['a']}-{r['b']}",
                              "label": f"{r['board']} + {other_label} {r['other']}",
                              "source_url": r["source_url"], "created_at": r["created_at"],
                              "notes": bool(r["extraction_notes"])})
    items.sort(key=lambda i: i["created_at"].timestamp() if i["created_at"] else 0, reverse=True)
    return items


def count_needs_review(conn) -> int:
    total = 0
    for table in REVIEW_TABLES:
        total += conn.execute(sql.SQL("SELECT COUNT(*) FROM {} WHERE review_status = 'needs_review'")
                              .format(sql.Identifier(table))).fetchone()[0]
    return total


def get_record(conn, table: str, key) -> dict | None:
    where, params = _where(table, key)
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(sql.SQL("SELECT * FROM {} WHERE ").format(sql.Identifier(table)) + where,
                           params).fetchone()


def columns(conn, table: str) -> list[Column]:
    """Editable columns, in table order (system columns and join keys left out)."""
    keys = set(JOIN_TABLES.get(table, ()))
    rows = conn.execute("SELECT column_name, data_type FROM information_schema.columns "
                        "WHERE table_name = %s ORDER BY ordinal_position", (table,)).fetchall()
    return [Column(n, t) for n, t in rows if n not in SYSTEM_COLUMNS and n not in keys]


# ---------------------------------------------------------------- validation + saving

def display_value(value) -> str:
    """DB value -> text for a form input."""
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def clean_value(table: str, col: Column, raw: str | None):
    """Form text -> DB value, normalized like the seed loader. Raises ValueError with a readable message."""
    raw = (raw or "").strip()
    if raw == "":
        if col.name in REQUIRED:
            raise ValueError("required")
        return None
    if (table, col.name) in CHOICES and raw not in CHOICES[(table, col.name)]:
        raise ValueError("must be one of " + ", ".join(CHOICES[(table, col.name)]))
    fn = NORMALIZERS.get((table, col.name))
    if fn:
        return fn(raw)
    if col.data_type == "ARRAY" or col.name in ARRAY_COLUMNS:
        return parse_pg_array(raw)
    if col.data_type == "integer":
        try:
            return int(raw)
        except ValueError:
            raise ValueError("must be a whole number")
    if col.data_type == "numeric":
        try:
            return Decimal(raw.lstrip("$").replace(",", ""))
        except InvalidOperation:
            raise ValueError("must be a number")
    if col.data_type == "boolean":
        if raw.lower() in ("true", "yes", "1"):
            return True
        if raw.lower() in ("false", "no", "0"):
            return False
        raise ValueError("must be true or false")
    return raw


def clean_form(table: str, cols: list[Column], form) -> tuple[dict, dict]:
    """Returns (values, errors). errors maps column name -> message."""
    values, errors = {}, {}
    for col in cols:
        try:
            values[col.name] = clean_value(table, col, form.get(col.name))
        except ValueError as e:
            errors[col.name] = str(e)
    return values, errors


def update_record(conn, table: str, key, values: dict) -> None:
    if not values:
        return
    where, params = _where(table, key)
    sets = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(c)) for c in values)
    conn.execute(sql.SQL("UPDATE {} SET ").format(sql.Identifier(table)) + sets + sql.SQL(" WHERE ") + where,
                 list(values.values()) + list(params))
    conn.commit()


# ---------------------------------------------------------------- CPU support rows for a board

def cpu_support_rows(conn, board_id: int) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute("SELECT s.*, c.brand || ' ' || c.model AS cpu FROM board_cpu_support s "
                           "JOIN cpus c ON c.id = s.cpu_id WHERE s.board_id = %s ORDER BY c.model",
                           (board_id,)).fetchall()


def add_cpu_support(conn, board_id: int, cpu_id: int, min_bios: str | None, source_url: str | None) -> None:
    """A reviewer adds a row from the manual's CPU support list. Approved, since a human entered it."""
    conn.execute("INSERT INTO board_cpu_support (board_id, cpu_id, min_bios, source_url, review_status) "
                 "VALUES (%s, %s, %s, %s, 'approved') ON CONFLICT (board_id, cpu_id) DO UPDATE "
                 "SET min_bios = EXCLUDED.min_bios, source_url = EXCLUDED.source_url, review_status = 'approved'",
                 (board_id, cpu_id, min_bios or None, source_url))
    conn.commit()
