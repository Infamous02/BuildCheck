"""Measure extraction accuracy against hand-labeled ground truth.

For each manual in eval/manuals.csv whose ground truth file has at least one value
filled in, run the existing extractor (ingest.extract.extract_motherboard) with each
method and compare field by field:

    correct        expected a value, got the same value (after normalization)
    wrong          expected a value, got a different one
    missing        expected a value, got none
    extra          expected blank (the manual doesn't state it), got a value: a possible hallucination
    correct_blank  expected blank, got blank

Methods: regex = the deterministic extractor alone; llm = the LLM alone (LM Studio by
default, see ingest/llm.py). Hybrid mode isn't scored separately: it is regex first with
the LLM filling gaps, so the two pure methods show where each one fails.

Ground truth: eval/ground_truth/<manual_id>.csv with columns field,expected_value,notes.
Leave expected_value blank when the manual doesn't state the field. Separate several
acceptable answers with | (e.g. a multi-SKU manual: "Z890 EAGLE WIFI7|Z890 EAGLE WIFI7 PLUS").

Usage:
    py -m eval.run_eval                         # every labeled manual, regex and llm
    py -m eval.run_eval --method regex          # no LLM needed
    py -m eval.run_eval --manual msi_x870e_gaming_plus_wifi --method both

Writes eval/results/eval_<timestamp>.csv and .md.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from engine.normalize import normalize_form_factor, normalize_mem_type, normalize_socket, parse_speed
from ingest.extract import FIELDS, extract_motherboard
from ingest.parse import ParsedDocument, parse_pdf
from ingest.schemas import normalize_manufacturer

ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = ROOT / "eval"
MANUALS_CSV = EVAL_DIR / "manuals.csv"
RESULTS_DIR = EVAL_DIR / "results"
PARSED_DIR = ROOT / "data" / "parsed"

METHODS = ("regex", "llm")
MODE_FOR = {"regex": "deterministic", "llm": "llm"}       # method -> extract_motherboard mode
RESULTS = ("correct", "wrong", "missing", "extra", "correct_blank")


# ---------------------------------------------------------------- normalization + scoring

def _squash(v) -> str:
    return re.sub(r"[\s\-_]+", "", str(v)).upper()


def _int(v) -> int:
    m = re.search(r"\d+", str(v))
    if not m:
        raise ValueError(f"no number in {v!r}")
    return int(m.group())


# Same helpers the loaders use, so "LGA 1851" == "LGA1851" and "Micro-ATX" == "mATX".
NORMALIZERS: dict[str, Callable] = {
    "manufacturer": lambda v: normalize_manufacturer(str(v)).upper(),
    "model": _squash,
    "socket": normalize_socket,
    "chipset": _squash,
    "form_factor": normalize_form_factor,
    "memory_type": normalize_mem_type,
    "memory_slots": _int,
    "max_memory_gb": _int,
    "max_memory_speed_mts": parse_speed,
}


def normalize(name: str, value) -> object | None:
    """Canonical form for comparison; None for blank. Unparseable values fall back to squashed text."""
    if value is None or str(value).strip() == "":
        return None
    try:
        return NORMALIZERS.get(name, _squash)(value)
    except ValueError:
        return _squash(value)


def score_field(name: str, expected: str | None, extracted) -> str:
    """One of RESULTS. `expected` may list several acceptable answers separated by |."""
    options = [normalize(name, e) for e in str(expected or "").split("|")]
    options = [o for o in options if o is not None]
    got = normalize(name, extracted)
    if not options:
        return "correct_blank" if got is None else "extra"
    if got is None:
        return "missing"
    return "correct" if got in options else "wrong"


# ---------------------------------------------------------------- inputs

def read_csv(path: Path) -> list[dict]:
    """CSV rows as dicts, skipping lines that start with #."""
    with path.open(encoding="utf-8", newline="") as f:
        lines = [ln for ln in f if not ln.lstrip().startswith("#")]
    return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(lines)]


def load_manuals(path: Path = MANUALS_CSV) -> list[dict]:
    return read_csv(path)


def load_ground_truth(path: Path) -> dict[str, str]:
    """field -> expected_value ('' when blank). Missing file -> {}."""
    if not path.is_file():
        return {}
    return {r["field"]: r.get("expected_value", "") for r in read_csv(path) if r.get("field")}


def is_labeled(truth: dict[str, str]) -> bool:
    return any(v for v in truth.values())


def load_doc(manual: dict) -> ParsedDocument:
    """Reuse data/parsed/*.json for this PDF if one exists; otherwise parse the PDF."""
    pdf = ROOT / manual["pdf_path"]
    for path in sorted(PARSED_DIR.glob("*.json")):
        try:
            source = json.loads(path.read_text(encoding="utf-8")).get("source_file")
        except (OSError, json.JSONDecodeError):
            continue
        if source == pdf.name:
            return ParsedDocument.from_json(path)
    return parse_pdf(pdf)


# ---------------------------------------------------------------- running

@dataclass
class FieldOutcome:
    field: str
    expected: str
    extracted: object
    result: str
    page: int | None = None
    evidence: str | None = None


@dataclass
class Run:
    manual_id: str
    method: str
    runtime_s: float = 0.0
    fields: list[FieldOutcome] = field(default_factory=list)
    error: str | None = None

    def count(self, result: str) -> int:
        return sum(f.result == result for f in self.fields)

    @property
    def right(self) -> int:
        return self.count("correct") + self.count("correct_blank")

    @property
    def total(self) -> int:
        return len(self.fields)

    @property
    def accuracy(self) -> float | None:
        return self.right / self.total if self.total else None


# extractor(doc, method) -> {field: (value, page, evidence)}
Extractor = Callable[[ParsedDocument, str], dict[str, tuple]]


def make_extractor(client_factory: Callable | None = None) -> Extractor:
    """The real extractor. The LLM client is created once, on the first llm run."""
    client = None

    def extract(doc: ParsedDocument, method: str) -> dict[str, tuple]:
        nonlocal client
        if method == "llm" and client is None:
            if client_factory is None:
                from ingest.llm import get_client
                client = get_client()
            else:
                client = client_factory()
        res = extract_motherboard(doc, MODE_FOR[method], client=client if method == "llm" else None)
        llm_failure = next((p for p in res.problems if p.startswith("LLM step failed")), None)
        if llm_failure:              # the extractor swallows this; for the eval it means the run failed
            raise RuntimeError(llm_failure)
        return {n: (getattr(res.record.data, n).value, getattr(res.record.data, n).page,
                    getattr(res.record.data, n).evidence) for n in FIELDS}

    return extract


def run_one(manual_id: str, method: str, doc: ParsedDocument, truth: dict[str, str], extractor: Extractor) -> Run:
    run = Run(manual_id, method)
    start = time.perf_counter()
    try:
        got = extractor(doc, method)
    except Exception as e:                       # record and move on to the next manual
        run.error = f"{type(e).__name__}: {e}"
        run.runtime_s = time.perf_counter() - start
        return run
    run.runtime_s = time.perf_counter() - start
    for name in FIELDS:
        value, page, evidence = got.get(name, (None, None, None))
        expected = truth.get(name, "")
        run.fields.append(FieldOutcome(name, expected, value, score_field(name, expected, value), page, evidence))
    return run


def evaluate(manuals: list[dict], methods: list[str], extractor: Extractor,
             doc_loader: Callable[[dict], ParsedDocument] = load_doc,
             truth_loader: Callable[[dict], dict] | None = None) -> tuple[list[Run], list[str]]:
    """Returns (runs, ids of manuals that aren't labeled yet)."""
    truth_loader = truth_loader or (lambda m: load_ground_truth(ROOT / m["ground_truth_csv"]))
    runs, not_labeled = [], []
    for manual in manuals:
        mid = manual["manual_id"]
        truth = truth_loader(manual)
        if not is_labeled(truth):
            not_labeled.append(mid)
            continue
        blank = [f for f in FIELDS if not truth.get(f)]
        if blank:
            print(f"  note: {mid} leaves {', '.join(blank)} blank; scored as 'manual doesn't state it'")
        try:
            doc = doc_loader(manual)
        except Exception as e:
            runs += [Run(mid, m, error=f"could not load document: {type(e).__name__}: {e}") for m in methods]
            continue
        for method in methods:
            print(f"  {mid:<36} {method:<6}", end="", flush=True)
            run = run_one(mid, method, doc, truth, extractor)
            print(f"ERROR {run.error}" if run.error else f"{run.right}/{run.total} in {run.runtime_s:.1f}s")
            runs.append(run)
    return runs, not_labeled


# ---------------------------------------------------------------- reports

def write_csv(runs: list[Run], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["manual_id", "method", "field", "expected", "extracted", "result", "page", "evidence",
                    "runtime_s", "error"])
        for run in runs:
            if run.error:
                w.writerow([run.manual_id, run.method, "", "", "", "error", "", "", f"{run.runtime_s:.2f}", run.error])
            for fo in run.fields:
                w.writerow([run.manual_id, run.method, fo.field, fo.expected,
                            "" if fo.extracted is None else fo.extracted, fo.result,
                            fo.page or "", fo.evidence or "", f"{run.runtime_s:.2f}", ""])


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x:.0%}"


def _md(text) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def markdown_report(runs: list[Run], manuals: list[dict], not_labeled: list[str], methods: list[str],
                    stamp: str) -> str:
    notes = {m["manual_id"]: m.get("difficulty_notes", "") for m in manuals}
    by = {(r.manual_id, r.method): r for r in runs}
    ids = list(dict.fromkeys(r.manual_id for r in runs))
    out = [f"# BuildCheck extraction evaluation ({stamp})", "",
           f"Fields scored per manual: {', '.join(FIELDS)} ({len(FIELDS)}).",
           "Accuracy = (correct + correct_blank) / fields scored. "
           "`extra` = the manual doesn't state the field but a value came back (possible hallucination).", ""]

    out += ["## Per manual", ""]
    head = "| Manual | Difficulty notes |"
    rule = "|---|---|"
    for m in methods:
        head += f" {m} correct/total | {m} accuracy | {m} runtime |"
        rule += "---:|---:|---:|"
    out += [head, rule]
    for mid in ids:
        row = f"| {mid} | {_md(notes.get(mid))} |"
        for m in methods:
            r = by.get((mid, m))
            if r is None:
                row += " | | |"
            elif r.error:
                row += f" error | — | {r.runtime_s:.1f}s |"
            else:
                row += f" {r.right}/{r.total} | {_pct(r.accuracy)} | {r.runtime_s:.1f}s |"
        out.append(row)

    out += ["", "## Overall", "",
            "| Method | Manuals run | Errors | Correct/total | Accuracy | Wrong | Missing | Extra (possible hallucinations) | Avg runtime |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for m in methods:
        rs = [r for r in runs if r.method == m]
        ok = [r for r in rs if not r.error]
        right, total = sum(r.right for r in ok), sum(r.total for r in ok)
        avg = sum(r.runtime_s for r in ok) / len(ok) if ok else None
        out.append(f"| {m} | {len(rs)} | {len(rs) - len(ok)} | {right}/{total} | {_pct(right / total if total else None)} | "
                   f"{sum(r.count('wrong') for r in ok)} | {sum(r.count('missing') for r in ok)} | "
                   f"{sum(r.count('extra') for r in ok)} | {'—' if avg is None else f'{avg:.1f}s'} |")

    out += ["", "## Accuracy by field", "", "| Field | " + " | ".join(methods) + " |",
            "|---|" + "---:|" * len(methods)]
    for name in FIELDS:
        cells = []
        for m in methods:
            fos = [fo for r in runs if r.method == m and not r.error for fo in r.fields if fo.field == name]
            right = sum(fo.result in ("correct", "correct_blank") for fo in fos)
            cells.append(f"{right}/{len(fos)}" if fos else "—")
        out.append(f"| {name} | " + " | ".join(cells) + " |")

    problems = [(r, fo) for r in runs if not r.error for fo in r.fields if fo.result in ("wrong", "missing", "extra")]
    out += ["", f"## Where extraction failed ({len(problems)} fields)", ""]
    if problems:
        out += ["| Manual | Method | Field | Result | Expected | Extracted | Page | Evidence |",
                "|---|---|---|---|---|---|---:|---|"]
        for r, fo in problems:
            out.append(f"| {r.manual_id} | {r.method} | {fo.field} | **{fo.result}** | {_md(fo.expected)} | "
                       f"{_md(fo.extracted)} | {fo.page or ''} | {_md(fo.evidence)} |")
    else:
        out.append("None.")

    errors = [r for r in runs if r.error]
    if errors:
        out += ["", "## Runs that failed entirely", ""]
        out += [f"- {r.manual_id} / {r.method}: {_md(r.error)}" for r in errors]
    if not_labeled:
        out += ["", "## Not labeled (skipped)", "",
                "Fill in eval/ground_truth/<manual_id>.csv to include these: " + ", ".join(not_labeled) + "."]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Score extraction against hand-labeled ground truth.")
    ap.add_argument("--manual", help="only this manual_id")
    ap.add_argument("--method", choices=["regex", "llm", "both"], default="both")
    ap.add_argument("--out-dir", type=Path, default=RESULTS_DIR)
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")

    manuals = load_manuals()
    if args.manual:
        manuals = [m for m in manuals if m["manual_id"] == args.manual]
        if not manuals:
            raise SystemExit(f"No manual {args.manual!r} in {MANUALS_CSV}")
    methods = list(METHODS) if args.method == "both" else [args.method]

    print(f"Evaluating {len(manuals)} manual(s) with {', '.join(methods)}")
    runs, not_labeled = evaluate(manuals, methods, make_extractor())
    if not_labeled:
        print(f"Not labeled (skipped): {', '.join(not_labeled)}")
    if not runs:
        print("Nothing to score. Fill in eval/ground_truth/<manual_id>.csv first.")
        return

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    csv_path, md_path = args.out_dir / f"eval_{stamp}.csv", args.out_dir / f"eval_{stamp}.md"
    write_csv(runs, csv_path)
    md_path.write_text(markdown_report(runs, manuals, not_labeled, methods, stamp), encoding="utf-8")
    print(f"\nWrote {csv_path}\n      {md_path}")


if __name__ == "__main__":
    main()
