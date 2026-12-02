"""Source citations for rule results: which document and page each verdict came from.

This is the traceability BuildCheck promises: every verdict points back to the
manufacturer document its values were read from. RULE_INPUTS lists the part fields
each rule in engine/rules.py reads. It's metadata only; the rules themselves are
not repeated here.

For an extracted record, `evidence` holds {column: {page, evidence, confidence}}
(written by db/load_extracted.py), so a citation carries the page and the quote.
Hand-entered rows only have a source_url; seed rows say SAMPLE.
"""
from __future__ import annotations

from dataclasses import dataclass

from engine.models import Build
from engine.rules import Result

SAMPLE = "SAMPLE"

# rule id -> [(build attribute, column)]. column None = cite the record as a whole.
RULE_INPUTS: dict[str, list[tuple[str, str | None]]] = {
    "R01": [("cpu", "socket"), ("board", "socket")],
    "R02": [("supported_cpu", None), ("board", None)],    # support list is in the board docs
    "R03": [("supported_cpu", "min_bios"), ("board", "shipped_bios"), ("board", "bios_flashback")],
    "R04": [("kit", "mem_type"), ("board", "mem_type")],
    "R05": [("kit", "mem_type"), ("cpu", "mem_type")],
    "R06": [("kit", "modules"), ("board", "mem_slots")],
    "R07": [("kit", "gb_per_module"), ("board", "max_mem_gb")],
    "R08": [("board", None)],                     # QVL comes from the board's documentation
    "R09": [("kit", "speed"), ("board", "max_mem_speed"), ("cpu", "max_mem_speed")],
    "R10": [("board", "form_factor"), ("case", "supported_form_factors")],
    "R11": [("gpu", "length_mm"), ("case", "max_gpu_mm")],
    "R12": [("gpu", None), ("cpu", "has_igpu")],
    "R13": [("cooler", "sockets"), ("cpu", "socket")],
    "R14": [("cooler", "height_mm"), ("case", "max_cooler_mm")],
    "R15": [("cooler", "radiator_mm"), ("case", "max_radiator_mm")],
    "R16": [("cpu", "tdp_w"), ("gpu", "tbp_w"), ("psu", "watts")],
    "R17": [("gpu", "requires_12v_2x6"), ("gpu", "pcie_8pin_required"), ("psu", "pcie_8pin"),
            ("psu", "form_factor"), ("case", "psu_form_factor")],
}

LABELS = {"cpu": "CPU", "board": "Board", "kit": "RAM", "gpu": "GPU", "case": "Case", "psu": "PSU",
          "cooler": "Cooler", "supported_cpu": "CPU support list"}


@dataclass(frozen=True)
class Citation:
    part: str                  # "Board"
    field: str | None          # "socket"
    document: str              # source_url: a file name, a URL, or SAMPLE
    page: int | None = None
    evidence: str | None = None

    @property
    def is_sample(self) -> bool:
        return self.document == SAMPLE

    @property
    def extracted(self) -> bool:
        """True when the value was read from a document page (has page + quote)."""
        return self.page is not None


def cite(build: Build, attr: str, column: str | None) -> Citation | None:
    part = getattr(build, attr, None)
    if part is None or not part.source_url:
        return None
    ev = (part.evidence or {}).get(column) if column else None
    if ev and ev.get("page"):
        return Citation(LABELS[attr], column, part.source_url, ev["page"], ev.get("evidence"))
    return Citation(LABELS[attr], column, part.source_url)


def rule_sources(build: Build, result: Result) -> list[Citation]:
    """Citations for one result: extracted (page-level) first, then whole-document, then SAMPLE."""
    found: list[Citation] = []
    for attr, column in RULE_INPUTS.get(result.rule_id, []):
        c = cite(build, attr, column)
        if c is None:
            continue
        if not c.extracted and any(f.part == c.part and f.document == c.document for f in found):
            continue                                  # one whole-document citation per part is enough
        found.append(c)
    return sorted(found, key=lambda c: (not c.extracted, c.is_sample))
