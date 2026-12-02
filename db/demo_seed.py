"""Save the demo builds (all SAMPLE parts) so the web app has one of each outcome to show.

    py -m db.demo_seed

Run it after `py -m db.load_seed`. Builds already saved under the same name are left
alone, so running it twice is harmless. Each build is checked after saving and the
script says so if a result doesn't match what the demo expects (for example after
someone edits the sample data).
"""
from __future__ import annotations

from db.connection import get_conn
from engine.checker import check, summary
from engine.repository import load_saved_build, save_build

# name -> (part ids for load_build, expected overall status, rule ids that must not PASS)
DEMO_BUILDS = {
    "Demo 1: Intel ATX gaming build (PASS)": (
        dict(cpu=1, board=1, kit=1, kit_qty=1, gpu=1, case=1, psu=2, cooler=1), "PASS", []),
    "Demo 2: RAM kit not on the board's QVL (WARN)": (
        dict(cpu=1, board=1, kit=5, kit_qty=1, gpu=1, case=1, psu=2, cooler=1), "WARN", ["R08"]),
    "Demo 3: AM5 CPU on an LGA1851 board (FAIL)": (
        dict(cpu=3, board=1, kit=1, kit_qty=1, gpu=1, case=1, psu=2, cooler=1), "FAIL", ["R01", "R02"]),
    "Demo 4: GPU too long for the mATX case (FAIL)": (
        dict(cpu=1, board=2, kit=1, kit_qty=1, gpu=2, case=2, psu=2, cooler=1), "FAIL", ["R11"]),
    "Demo 5: CPU needs a newer BIOS (WARN)": (
        dict(cpu=4, board=3, kit=5, kit_qty=1, gpu=1, case=1, psu=2, cooler=3), "WARN", ["R03"]),
}


def demo_seed(conn) -> list[tuple[int, str, str, list[str]]]:
    """Save any missing demo builds. Returns (id, name, overall, non-PASS rule ids) for each."""
    out = []
    for name, (parts, _, _) in DEMO_BUILDS.items():
        row = conn.execute("SELECT id FROM builds WHERE name = %s ORDER BY id LIMIT 1", (name,)).fetchone()
        build_id = row[0] if row else save_build(conn, name, parts)
        results = check(load_saved_build(conn, build_id))
        flagged = [r.rule_id for r in results if r.status in ("WARN", "FAIL")]
        out.append((build_id, name, summary(results), flagged))
    return out


def main() -> None:
    with get_conn() as conn:
        rows = demo_seed(conn)
    problems = 0
    for build_id, name, overall, flagged in rows:
        _, expected, must_flag = DEMO_BUILDS[name]
        ok = overall == expected and set(must_flag) <= set(flagged)
        problems += not ok
        print(f"  build {build_id:<4}{overall:<6}{'' if ok else '(expected ' + expected + ') '}{name}"
              + (f"   [{', '.join(flagged)}]" if flagged else ""))
    print("Demo builds ready: open http://127.0.0.1:8000/builds" if not problems
          else f"{problems} demo build(s) don't match the expected result; check the sample data.")


if __name__ == "__main__":
    main()
