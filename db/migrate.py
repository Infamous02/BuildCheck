"""Apply database migrations (db/migrations/NNN_name.sql) that haven't been applied yet.

Each applied file is recorded in the schema_migrations table, so running this again
does nothing. A fresh database built by `py -m db.load_seed` already has every
migration (schema.sql includes them and records them as applied).

Usage:
    py -m db.migrate            # uses DATABASE_URL
    py -m db.migrate --status   # list applied / pending without changing anything
"""
from __future__ import annotations

import argparse
from pathlib import Path

from db.connection import get_conn

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def migration_files(folder: Path = MIGRATIONS_DIR) -> list[Path]:
    return sorted(folder.glob("*.sql"))


def applied_versions(conn) -> set[str]:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations ("
                 "version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now())")
    return {r[0] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}


def migrate(conn, folder: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending migrations in filename order, each in its own transaction. Returns what ran."""
    done = applied_versions(conn)
    conn.commit()
    ran = []
    for path in migration_files(folder):
        if path.stem in done:
            continue
        with conn.transaction():
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.stem,))
        ran.append(path.stem)
    return ran


def main() -> None:
    ap = argparse.ArgumentParser(description="Apply pending BuildCheck database migrations.")
    ap.add_argument("--status", action="store_true", help="show applied/pending and exit")
    args = ap.parse_args()
    with get_conn() as conn:
        if args.status:
            done = applied_versions(conn)
            conn.commit()
            for path in migration_files():
                print(f"  {'applied' if path.stem in done else 'PENDING':<9}{path.name}")
            return
        ran = migrate(conn)
    print("Applied: " + ", ".join(ran) if ran else "Database is up to date.")


if __name__ == "__main__":
    main()
