"""Tests for rule source citations (engine/sources.py). No database needed."""
from dataclasses import replace

from engine.checker import check
from engine.rules import RULES
from engine.sources import RULE_INPUTS, rule_sources

EVIDENCE = {"socket": {"page": 17, "evidence": "Processor socket AM5", "confidence": 1.0},
            "mem_type": {"page": 17, "evidence": "4x DDR5 memory slots", "confidence": 1.0}}


def by_id(build):
    return {r.rule_id: r for r in check(build)}


def test_every_rule_has_inputs():
    assert set(RULE_INPUTS) == {r.rule_id for r in RULES}


def test_extracted_value_cites_document_and_page(good_build, board):
    b = replace(good_build, board=replace(board, source_url="X870E.pdf", evidence=EVIDENCE))
    cites = rule_sources(b, by_id(b)["R01"])
    first = cites[0]
    assert (first.part, first.field, first.document, first.page) == ("Board", "socket", "X870E.pdf", 17)
    assert first.evidence == "Processor socket AM5"
    assert cites[0].extracted and not cites[0].is_sample


def test_hand_entered_record_cites_document_only(good_build, cpu):
    b = replace(good_build, cpu=replace(cpu, source_url="https://example.com/cpu-spec"))
    cites = rule_sources(b, by_id(b)["R01"])
    assert [(c.part, c.document, c.page) for c in cites] == [("CPU", "https://example.com/cpu-spec", None)]


def test_sample_rows_are_marked_sample(good_build, cpu, board):
    b = replace(good_build, cpu=replace(cpu, source_url="SAMPLE"), board=replace(board, source_url="SAMPLE"))
    cites = rule_sources(b, by_id(b)["R01"])
    assert cites and all(c.is_sample for c in cites)


def test_missing_gpu_is_not_cited(good_build):
    b = replace(good_build, gpu=None)
    assert all(c.part != "GPU" for c in rule_sources(b, by_id(b)["R12"]))
