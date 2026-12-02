"""SQL for loading builds and managing review status. Only approved rows are used in checks."""
from __future__ import annotations

from dataclasses import fields

from psycopg import sql
from psycopg.rows import dict_row

from engine.models import (BoardCpuSupport, Build, Case, Cooler, Cpu, Gpu, MemoryKit, Motherboard,
                           Psu)

PART_TABLES = {
    "cpus": Cpu, "motherboards": Motherboard, "memory_kits": MemoryKit, "gpus": Gpu,
    "cases": Case, "psus": Psu, "coolers": Cooler,
}
REVIEW_STATUSES = ("approved", "needs_review", "rejected")
# join table -> its two key columns (no id column; the pair is the primary key)
JOIN_TABLES = {"board_cpu_support": ("board_id", "cpu_id"), "board_qvl": ("board_id", "kit_id")}


class PartNotApproved(Exception):
    pass


def _to_dataclass(cls, row: dict):
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in row.items() if k in names})


def get_part(conn, table: str, part_id: int):
    """Fetch one approved part as a dataclass. Raises PartNotApproved if missing or not approved."""
    cls = PART_TABLES[table]
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(sql.SQL("SELECT * FROM {} WHERE id = %s").format(sql.Identifier(table)),
                          (part_id,)).fetchone()
    if row is None:
        raise PartNotApproved(f"{table} id {part_id} does not exist")
    if row["review_status"] != "approved":
        raise PartNotApproved(f"{table} id {part_id} ({row['brand']} {row['model']}) is "
                              f"'{row['review_status']}', not approved; approve it with "
                              f"`py -m engine.cli review --table {table} --id {part_id} --approve`")
    return _to_dataclass(cls, row)


def load_build(conn, *, cpu: int, board: int, kit: int, case: int, psu: int,
               kit_qty: int = 1, gpu: int | None = None, cooler: int | None = None) -> Build:
    cpu_p = get_part(conn, "cpus", cpu)
    board_p = get_part(conn, "motherboards", board)
    with conn.cursor(row_factory=dict_row) as cur:
        support = cur.execute(
            "SELECT * FROM board_cpu_support WHERE board_id = %s AND cpu_id = %s AND review_status = 'approved'",
            (board, cpu)).fetchone()
        qvl = cur.execute("SELECT kit_id FROM board_qvl WHERE board_id = %s AND review_status = 'approved'",
                          (board,)).fetchall()
    return Build(
        cpu=cpu_p,
        board=board_p,
        kit=get_part(conn, "memory_kits", kit),
        kit_qty=kit_qty,
        case=get_part(conn, "cases", case),
        psu=get_part(conn, "psus", psu),
        gpu=get_part(conn, "gpus", gpu) if gpu is not None else None,
        cooler=get_part(conn, "coolers", cooler) if cooler is not None else None,
        supported_cpu=_to_dataclass(BoardCpuSupport, support) if support else None,
        qvl_kit_ids={r["kit_id"] for r in qvl},
    )


# ---------------------------------------------------------------- saved builds
# A saved build stores part ids only. Results and the quote are recomputed every time
# it's opened, so they always reflect the current approved data.

BUILD_PARTS = ("cpu", "board", "kit", "gpu", "case", "psu", "cooler")   # load_build() keyword names


def save_build(conn, name: str, part_ids: dict) -> int:
    """part_ids uses load_build()'s names: cpu, board, kit, kit_qty, gpu, case, psu, cooler."""
    new_id = conn.execute(
        "INSERT INTO builds (name, cpu_id, board_id, kit_id, kit_qty, gpu_id, case_id, psu_id, cooler_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (name, part_ids.get("cpu"), part_ids.get("board"), part_ids.get("kit"), part_ids.get("kit_qty") or 1,
         part_ids.get("gpu"), part_ids.get("case"), part_ids.get("psu"), part_ids.get("cooler"))).fetchone()[0]
    conn.commit()
    return new_id


def _build_row(row: dict) -> dict:
    """builds table row -> {id, name, created_at, cpu, board, kit, kit_qty, gpu, case, psu, cooler}."""
    out = {"id": row["id"], "name": row["name"], "created_at": row["created_at"], "kit_qty": row["kit_qty"] or 1}
    out.update({p: row[f"{p}_id"] for p in BUILD_PARTS})
    return out


def get_build(conn, build_id: int) -> dict | None:
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute("SELECT * FROM builds WHERE id = %s", (build_id,)).fetchone()
    return _build_row(row) if row else None


def list_builds(conn) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("SELECT * FROM builds ORDER BY created_at DESC, id DESC").fetchall()
    return [_build_row(r) for r in rows]


def build_part_ids(saved: dict) -> dict:
    """A get_build() dict -> keyword arguments for load_build()."""
    return {p: saved[p] for p in BUILD_PARTS + ("kit_qty",)}


def load_saved_build(conn, build_id: int) -> Build:
    saved = get_build(conn, build_id)
    if saved is None:
        raise PartNotApproved(f"builds id {build_id} does not exist")
    return load_build(conn, **build_part_ids(saved))


def list_parts(conn, table: str) -> list[tuple]:
    if table not in PART_TABLES:
        raise ValueError(f"unknown table {table!r}")
    return conn.execute(sql.SQL("SELECT id, brand, model, review_status FROM {} ORDER BY id")
                        .format(sql.Identifier(table))).fetchall()


def set_review_status(conn, table: str, part_id, status: str) -> tuple | None:
    """Set review_status on one record. Used by the CLI and the web review queue.

    Part tables take an int id and return (id, brand, model). Join tables
    (JOIN_TABLES) take a (board_id, other_id) tuple and return (key, 'board N', 'cpu M').
    Returns None if there is no such row.
    """
    if status not in REVIEW_STATUSES:
        raise ValueError(f"unknown status {status!r}")
    if table in JOIN_TABLES:
        a, b = JOIN_TABLES[table]
        row = conn.execute(sql.SQL("UPDATE {} SET review_status = %s WHERE {} = %s AND {} = %s RETURNING {}, {}")
                           .format(sql.Identifier(table), sql.Identifier(a), sql.Identifier(b),
                                   sql.Identifier(a), sql.Identifier(b)),
                           (status, part_id[0], part_id[1])).fetchone()
        conn.commit()
        return (f"{row[0]}-{row[1]}", f"board {row[0]}", f"{b.removesuffix('_id')} {row[1]}") if row else None
    if table not in PART_TABLES:
        raise ValueError(f"unknown table {table!r}")
    row = conn.execute(sql.SQL("UPDATE {} SET review_status = %s WHERE id = %s RETURNING id, brand, model")
                       .format(sql.Identifier(table)), (status, part_id)).fetchone()
    conn.commit()
    return row


def get_settings(conn) -> dict[str, str]:
    """Business settings (labor fee, tax rate, name, email, quote validity) as strings."""
    return dict(conn.execute("SELECT key, value FROM settings").fetchall())


def list_options(conn, table: str) -> list[dict]:
    """Approved parts for a picker (all columns). Never needs_review or rejected rows."""
    if table not in PART_TABLES:
        raise ValueError(f"unknown table {table!r}")
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(sql.SQL("SELECT * FROM {} WHERE review_status = 'approved' ORDER BY brand, model, id")
                           .format(sql.Identifier(table))).fetchall()
