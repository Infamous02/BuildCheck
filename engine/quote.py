"""Customer quote for a build: line items, labor, tax and plain-language notes.

The quote never re-checks compatibility. It takes the results from engine.checker
(the same ones the CLI and web page show) and turns them into money and words a
customer can read.

    results = check(build)
    quote = build_quote(build, results, get_settings(conn))
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from engine.checker import summary
from engine.models import Build
from engine.rules import FAIL, WARN, Result

CENT = Decimal("0.01")
NOT_BUILDABLE = "Not buildable: resolve issues before ordering."

# WARN results rewritten for a customer. Rules without an entry use GENERIC_WARN.
# (A rule can also WARN because a spec value is missing; GENERIC_WARN covers that too.)
CUSTOMER_MESSAGES = {
    "R03": "Your processor needs a newer motherboard BIOS than the board ships with; "
           "we'll update the BIOS before installing the CPU.",
    "R08": "This RAM kit isn't on the motherboard's tested list; we'll stability-test it before delivery.",
    "R09": "Your memory is rated faster than this CPU and motherboard support, so it will run "
           "at a slightly lower speed. Performance impact is small.",
    "R16": "The power supply covers this build but with little spare capacity; we'll load-test it, "
           "and a larger unit is worth considering for future upgrades.",
}
GENERIC_WARN = "We'll manually verify one compatibility detail ({name}) before ordering."
MISSING_DATA = "Missing part data"


@dataclass
class QuoteLine:
    category: str
    description: str        # brand + model
    qty: int
    unit_price: Decimal | None
    line_total: Decimal | None


@dataclass
class Quote:
    lines: list[QuoteLine]
    parts_subtotal: Decimal
    labor_fee: Decimal
    tax: Decimal            # tax on parts only
    total: Decimal
    missing_prices: list[str]
    overall_status: str     # from engine.checker.summary
    buildable: bool         # False if any rule FAILs
    customer_notes: list[str] = field(default_factory=list)

    @property
    def status_text(self) -> str:
        return "Ready to order" if self.buildable else NOT_BUILDABLE


def money(value) -> Decimal:
    """Any number or numeric string -> Decimal rounded to cents (half up)."""
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def customer_message(result: Result) -> str:
    if result.message.startswith(MISSING_DATA):
        return GENERIC_WARN.format(name=result.name.lower())
    return CUSTOMER_MESSAGES.get(result.rule_id, GENERIC_WARN.format(name=result.name.lower()))


def quote_lines(build: Build) -> list[QuoteLine]:
    parts = [("CPU", build.cpu, 1), ("Motherboard", build.board, 1), ("Memory", build.kit, build.kit_qty),
             ("GPU", build.gpu, 1), ("Case", build.case, 1), ("Power supply", build.psu, 1),
             ("CPU cooler", build.cooler, 1)]
    lines = []
    for category, part, qty in parts:
        if part is None:             # no discrete GPU / stock cooler
            continue
        unit = money(part.price_usd) if part.price_usd is not None else None
        lines.append(QuoteLine(category, f"{part.brand} {part.model}", qty, unit,
                               money(unit * qty) if unit is not None else None))
    return lines


def build_quote(build: Build, results: list[Result], settings: dict[str, str]) -> Quote:
    lines = quote_lines(build)
    subtotal = money(sum((ln.line_total for ln in lines if ln.line_total is not None), Decimal(0)))
    labor = money(settings.get("labor_fee_usd", "0"))
    tax = money(subtotal * Decimal(settings.get("tax_rate", "0")))
    notes = list(dict.fromkeys(customer_message(r) for r in results if r.status == WARN))
    return Quote(
        lines=lines,
        parts_subtotal=subtotal,
        labor_fee=labor,
        tax=tax,
        total=money(subtotal + labor + tax),
        missing_prices=[f"{ln.category}: {ln.description}" for ln in lines if ln.unit_price is None],
        overall_status=summary(results),
        buildable=not any(r.status == FAIL for r in results),
        customer_notes=notes,
    )
