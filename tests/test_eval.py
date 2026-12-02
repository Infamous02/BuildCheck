"""Tests for the extraction evaluation scoring (eval/run_eval.py). No LLM calls, no PDFs."""
import csv

import pytest

from eval.run_eval import (FIELDS, evaluate, is_labeled, load_ground_truth, load_manuals, markdown_report,
                           normalize, read_csv, score_field, write_csv)
from ingest.parse import ParsedDocument


# ---------------------------------------------------------------- scoring one field

@pytest.mark.parametrize("name, expected, extracted, result", [
    ("socket", "LGA1851", "LGA 1851", "correct"),              # normalized like the loaders
    ("form_factor", "mATX", "Micro-ATX", "correct"),
    ("memory_type", "DDR5", "ddr5", "correct"),
    ("max_memory_speed_mts", "7200", 7200, "correct"),
    ("max_memory_speed_mts", "DDR5-7200", "7200", "correct"),
    ("manufacturer", "GIGABYTE", "Gigabyte", "correct"),
    ("model", "Z890 EAGLE WIFI7", "z890 eagle wifi7", "correct"),
    ("max_memory_gb", "256", 192, "wrong"),
    ("socket", "AM5", None, "missing"),
    ("max_memory_speed_mts", "", 8000, "extra"),               # manual doesn't say; extractor invented one
    ("max_memory_speed_mts", "", None, "correct_blank"),
    ("model", "Z890 EAGLE WIFI7|Z890 EAGLE WIFI7 PLUS", "Z890 EAGLE WIFI7 PLUS", "correct"),   # multi-SKU
    ("model", "Z890 EAGLE WIFI7|Z890 EAGLE WIFI7 PLUS", "MAG Series", "wrong"),
])
def test_score_field(name, expected, extracted, result):
    assert score_field(name, expected, extracted) == result


def test_normalize_blank_and_garbage():
    assert normalize("socket", "  ") is None
    assert normalize("socket", "Slot 1") == "SLOT1"            # unparseable -> compared as text, no crash


# ---------------------------------------------------------------- whole runs with a fake extractor

TRUTH = {"manufacturer": "MSI", "model": "X870E GAMING PLUS WIFI", "socket": "AM5", "chipset": "X870E",
         "form_factor": "ATX", "memory_type": "DDR5", "memory_slots": "4", "max_memory_gb": "256",
         "max_memory_speed_mts": ""}                                    # the manual states no max speed

EXTRACTED = {
    "regex": {"manufacturer": ("MSI", 2, "MSI"), "model": ("X870E GAMING PLUS WIFI", 1, "X870E GAMING PLUS WIFI"),
              "socket": ("AM5", 17, "socket AM5"), "chipset": ("X870E", 17, "AMD X870E Chipset"),
              "form_factor": ("ATX", 20, "ATX Form Factor"), "memory_type": ("DDR5", 17, "4x DDR5"),
              "memory_slots": (4, 17, "4x DDR5 memory slots"), "max_memory_gb": (None, None, None),
              "max_memory_speed_mts": (None, None, None)},
    "llm": {"manufacturer": ("MSI", 2, "MSI"), "model": ("MAG Series", 1, "MAG Series"),
            "socket": ("AM5", 17, "socket AM5"), "chipset": ("X870E", 17, "AMD X870E Chipset"),
            "form_factor": ("ATX", 20, "ATX Form Factor"), "memory_type": ("DDR5", 17, "4x DDR5"),
            "memory_slots": (4, 17, "4x DDR5 memory slots"), "max_memory_gb": (256, 17, "up to 256GB"),
            "max_memory_speed_mts": (8000, 17, "DDR5 8000")},
}
DOC = ParsedDocument(doc_id="x", source_file="x.pdf", page_count=1, pages=[])
MANUALS = [{"manual_id": "msi", "ground_truth_csv": "", "difficulty_notes": "multi-SKU manual"},
           {"manual_id": "unlabeled", "ground_truth_csv": "", "difficulty_notes": ""},
           {"manual_id": "broken", "ground_truth_csv": "", "difficulty_notes": "scanned"}]


def fake_extractor(doc, method):
    return EXTRACTED[method]


def truth_for(manual):
    return {"msi": TRUTH, "broken": TRUTH}.get(manual["manual_id"], {f: "" for f in FIELDS})


def doc_for(manual):
    if manual["manual_id"] == "broken":
        raise OSError("file not found")
    return DOC


@pytest.fixture
def outcome():
    return evaluate(MANUALS, ["regex", "llm"], fake_extractor, doc_loader=doc_for, truth_loader=truth_for)


def test_runs_are_scored_per_method(outcome):
    runs, not_labeled = outcome
    by = {(r.manual_id, r.method): r for r in runs}
    regex, llm = by[("msi", "regex")], by[("msi", "llm")]
    assert regex.total == llm.total == len(FIELDS)
    assert (regex.count("correct"), regex.count("missing"), regex.count("correct_blank")) == (7, 1, 1)
    assert (llm.count("correct"), llm.count("wrong"), llm.count("extra")) == (7, 1, 1)
    assert regex.right == 8 and llm.right == 7
    assert not_labeled == ["unlabeled"]


def test_a_failing_manual_is_recorded_and_the_rest_continue(outcome):
    runs, _ = outcome
    broken = [r for r in runs if r.manual_id == "broken"]
    assert len(broken) == 2 and all("file not found" in r.error for r in broken)
    assert any(r.manual_id == "msi" and not r.error for r in runs)


def test_extractor_exception_becomes_run_error():
    def boom(doc, method):
        raise ConnectionError("LM Studio not running")
    runs, _ = evaluate(MANUALS[:1], ["llm"], boom, doc_loader=doc_for, truth_loader=truth_for)
    assert runs[0].error == "ConnectionError: LM Studio not running" and runs[0].fields == []


def test_reports(outcome, tmp_path):
    runs, not_labeled = outcome
    path = tmp_path / "eval.csv"
    write_csv(runs, path)
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert len(rows) == 2 * len(FIELDS) + 2                      # 2 good runs + 2 error rows
    extra = next(r for r in rows if r["method"] == "llm" and r["field"] == "max_memory_speed_mts")
    assert (extra["result"], extra["extracted"], extra["page"], extra["evidence"]) == ("extra", "8000", "17", "DDR5 8000")

    md = markdown_report(runs, MANUALS, not_labeled, ["regex", "llm"], "test")
    assert "| msi | multi-SKU manual | 8/9 | 89% |" in md
    assert "| regex | 2 | 1 | 8/9 | 89% | 0 | 1 | 0 |" in md
    assert "| llm | 2 | 1 | 7/9 | 78% | 1 | 0 | 1 |" in md
    assert "| msi | llm | max_memory_speed_mts | **extra** |" in md
    assert "## Not labeled (skipped)" in md and "unlabeled" in md
    assert "broken / regex: could not load document" in md


# ---------------------------------------------------------------- input files

def test_ground_truth_files(tmp_path):
    p = tmp_path / "gt.csv"
    p.write_text("field,expected_value,notes\nsocket,AM5,\nchipset,,not stated\n", encoding="utf-8")
    truth = load_ground_truth(p)
    assert truth == {"socket": "AM5", "chipset": ""} and is_labeled(truth)
    assert not is_labeled({"socket": "", "chipset": ""})
    assert load_ground_truth(tmp_path / "missing.csv") == {}


def test_read_csv_skips_comment_lines(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text("# a comment\nmanual_id,pdf_path\n# another\nabc,data/raw/x.pdf\n", encoding="utf-8")
    assert read_csv(p) == [{"manual_id": "abc", "pdf_path": "data/raw/x.pdf"}]


def test_repo_manuals_csv_points_at_real_files():
    from pathlib import Path
    manuals = load_manuals()
    assert len(manuals) >= 8
    for m in manuals:
        assert Path(m["pdf_path"]).is_file(), m["pdf_path"]
        assert Path(m["ground_truth_csv"]).is_file(), m["ground_truth_csv"]
