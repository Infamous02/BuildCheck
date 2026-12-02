"""Tests for the customer quote (engine/quote.py). No database needed."""
from dataclasses import replace
from decimal import Decimal

from engine.checker import check
from engine.quote import CUSTOMER_MESSAGES, NOT_BUILDABLE, build_quote, money
from engine.rules import FAIL, PASS, WARN, Result

SETTINGS = {"labor_fee_usd": "150.00", "tax_rate": "0.0725"}


def priced(good_build, **prices):
    """good_build with a price on every part (overridable per part)."""
    p = {"cpu": "400.00", "board": "280.00", "kit": "110.00", "gpu": "550.00",
         "case": "100.00", "psu": "130.00", "cooler": "40.00", **prices}
    return replace(good_build, **{k: replace(getattr(good_build, k), price_usd=None if v is None else Decimal(v))
                                  for k, v in p.items()})


def test_subtotal_tax_total_math(good_build):
    b = priced(good_build)
    q = build_quote(b, check(b), SETTINGS)
    assert q.parts_subtotal == Decimal("1610.00")
    assert q.labor_fee == Decimal("150.00")
    assert q.tax == Decimal("116.73")            # 1610 * 0.0725 = 116.725 -> half up
    assert q.total == Decimal("1876.73")         # tax is on parts only, not labor
    assert q.missing_prices == []
    assert q.buildable and q.overall_status == PASS


def test_money_rounds_half_up():
    assert money("0.125") == Decimal("0.13")
    assert money(Decimal("2.675")) == Decimal("2.68")


def test_missing_price_is_listed_and_left_out_of_subtotal(good_build):
    b = priced(good_build, gpu=None)
    q = build_quote(b, check(b), SETTINGS)
    assert q.parts_subtotal == Decimal("1060.00")
    assert q.missing_prices == [f"GPU: {b.gpu.brand} {b.gpu.model}"]
    gpu_line = next(ln for ln in q.lines if ln.category == "GPU")
    assert gpu_line.unit_price is None and gpu_line.line_total is None


def test_ram_kit_quantity_multiplies(good_build):
    b = replace(priced(good_build), kit_qty=2)
    q = build_quote(b, check(b), SETTINGS)
    ram = next(ln for ln in q.lines if ln.category == "Memory")
    assert (ram.qty, ram.unit_price, ram.line_total) == (2, Decimal("110.00"), Decimal("220.00"))
    assert q.parts_subtotal == Decimal("1720.00")


def test_no_gpu_or_cooler_means_no_line(good_build):
    b = replace(priced(good_build), gpu=None, cooler=None)
    q = build_quote(b, check(b), SETTINGS)
    assert [ln.category for ln in q.lines] == ["CPU", "Motherboard", "Memory", "Case", "Power supply"]


def test_failing_build_still_quotes_but_is_not_buildable(good_build):
    b = priced(good_build)
    b = replace(b, cpu=replace(b.cpu, socket="AM5"))
    q = build_quote(b, check(b), SETTINGS)
    assert q.overall_status == FAIL and not q.buildable
    assert q.status_text == NOT_BUILDABLE
    assert q.total > 0


def test_warn_results_become_customer_notes(good_build):
    b = replace(priced(good_build), qvl_kit_ids=set())            # kit off the QVL -> R08 WARN
    q = build_quote(b, check(b), SETTINGS)
    assert q.overall_status == WARN and q.buildable
    assert q.customer_notes == [CUSTOMER_MESSAGES["R08"]]
    assert "tested list" in q.customer_notes[0]


def test_unmapped_and_missing_data_warns_get_generic_note(good_build):
    results = [Result("R06", "Module count fits slots", WARN, "Missing part data for this rule; verify manually"),
               Result("R01", "CPU socket matches board", PASS, "ok")]
    q = build_quote(priced(good_build), results, SETTINGS)
    assert q.customer_notes == ["We'll manually verify one compatibility detail (module count fits slots) "
                                "before ordering."]
