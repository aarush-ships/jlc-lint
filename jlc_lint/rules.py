from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .catalog import Catalog, Part, detect_component_class, normalize_package
from .parser import BomItem

ECONOMIC_SETUP_FEE = 8.00
STANDARD_SETUP_FEE = 25.00
EXTENDED_FEE = 3.00
MAX_ECONOMIC_LINES = 300
LOW_STOCK_THRESHOLD = 100
SWAP_MIN_STOCK = 1000

_STANDARD_ONLY_PKGS = {"0201", "01005"}


@dataclass
class Finding:
    code: str
    severity: str
    refs: list[str]
    lcsc: str
    message: str
    cost_impact: float = 0.0
    swap: Part | None = None


@dataclass
class SwapSuggestion:
    refs: list[str]
    current_lcsc: str
    value: str
    package: str
    swap_lcsc: str
    swap_tier: str
    swap_stock: int
    savings: float


@dataclass
class LintResult:
    source: str
    items: list[BomItem]
    findings: list[Finding] = field(default_factory=list)
    swaps: list[SwapSuggestion] = field(default_factory=list)
    economic_eligible: bool = True
    extended_count: int = 0
    extended_fees: float = 0.0
    potential_savings: float = 0.0
    estimated_setup_fee: float = ECONOMIC_SETUP_FEE

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "ERROR")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "WARN")


def lint_bom(source: str, items: list[BomItem], catalog: Catalog) -> LintResult:
    active = [it for it in items if not it.dnp]
    res = LintResult(source=source, items=active)

    if len(active) > MAX_ECONOMIC_LINES:
        res.economic_eligible = False
        res.findings.append(
            Finding(
                code="E003",
                severity="ERROR",
                refs=[],
                lcsc="",
                message=f"BOM has {len(active)} unique active lines (Economic PCBA cap is {MAX_ECONOMIC_LINES})",
                cost_impact=STANDARD_SETUP_FEE - ECONOMIC_SETUP_FEE,
            )
        )

    sides = {it.side for it in active if it.side in {"top", "bottom"}}
    if {"top", "bottom"}.issubset(sides):
        res.economic_eligible = False
        bottom_refs = [r for it in active if it.side == "bottom" for r in it.refs]
        res.findings.append(
            Finding(
                code="E002",
                severity="ERROR",
                refs=bottom_refs[:8],
                lcsc="",
                message="Double-sided SMD placement detected (top + bottom) — disqualifies Economic PCBA",
                cost_impact=STANDARD_SETUP_FEE - ECONOMIC_SETUP_FEE,
            )
        )

    lcsc_rows: dict[str, list[BomItem]] = defaultdict(list)
    seen_extended: set[str] = set()

    for it in active:
        if not it.lcsc:
            res.findings.append(
                Finding(
                    code="W004",
                    severity="WARN",
                    refs=it.refs,
                    lcsc="",
                    message=f"Missing LCSC part number for {it.value or it.footprint or 'component'}",
                )
            )
            continue

        lcsc_rows[it.lcsc].append(it)
        part = catalog.get(it.lcsc)
        pkg = normalize_package(part.package if part and part.package else it.footprint)

        is_std_pkg = pkg in _STANDARD_ONLY_PKGS or "BGA" in pkg
        if (part and part.standard_only) or is_std_pkg:
            res.economic_eligible = False
            reason = f"package {pkg}" if is_std_pkg else "marked Standard Only"
            res.findings.append(
                Finding(
                    code="E001",
                    severity="ERROR",
                    refs=it.refs,
                    lcsc=it.lcsc,
                    message=f"{it.lcsc} ({reason}) silently forces Standard PCBA (+${STANDARD_SETUP_FEE - ECONOMIC_SETUP_FEE:.2f} setup)",
                    cost_impact=STANDARD_SETUP_FEE - ECONOMIC_SETUP_FEE,
                )
            )

        if part:
            if part.stock == 0:
                res.findings.append(
                    Finding(
                        code="W003",
                        severity="WARN",
                        refs=it.refs,
                        lcsc=it.lcsc,
                        message=f"{it.lcsc} is out of stock (0 pcs)",
                    )
                )
            elif part.stock < LOW_STOCK_THRESHOLD:
                res.findings.append(
                    Finding(
                        code="W003",
                        severity="WARN",
                        refs=it.refs,
                        lcsc=it.lcsc,
                        message=f"{it.lcsc} has low stock ({part.stock} pcs < {LOW_STOCK_THRESHOLD})",
                    )
                )

            if part.tier == "Extended" and it.lcsc not in seen_extended:
                seen_extended.add(it.lcsc)
                res.extended_count += 1
                res.extended_fees += EXTENDED_FEE

                comp_cls = detect_component_class(it.refs, part.category, it.value or part.value, it.footprint or part.package)
                swap = catalog.find_basic_swap(
                    comp_cls,
                    it.value or part.value,
                    pkg,
                    min_stock=SWAP_MIN_STOCK,
                )
                msg = f"{it.lcsc} is Extended (+${EXTENDED_FEE:.2f} feeder fee)"
                if swap:
                    msg += f" -> swap to {swap.tier} {swap.lcsc} ({swap.stock:,} in stock)"
                    res.swaps.append(
                        SwapSuggestion(
                            refs=it.refs,
                            current_lcsc=it.lcsc,
                            value=it.value or part.value,
                            package=pkg,
                            swap_lcsc=swap.lcsc,
                            swap_tier=swap.tier,
                            swap_stock=swap.stock,
                            savings=EXTENDED_FEE,
                        )
                    )
                    res.potential_savings += EXTENDED_FEE

                res.findings.append(
                    Finding(
                        code="W001",
                        severity="WARN",
                        refs=it.refs,
                        lcsc=it.lcsc,
                        message=msg,
                        cost_impact=EXTENDED_FEE,
                        swap=swap,
                    )
                )

    for lcsc, rows in lcsc_rows.items():
        if len(rows) > 1:
            merged_refs = [r for row in rows for r in row.refs]
            res.findings.append(
                Finding(
                    code="W002",
                    severity="WARN",
                    refs=merged_refs,
                    lcsc=lcsc,
                    message=f"Duplicate LCSC {lcsc} split across {len(rows)} BOM rows (triggers JLCPCB untick bug)",
                )
            )

    res.estimated_setup_fee = ECONOMIC_SETUP_FEE if res.economic_eligible else STANDARD_SETUP_FEE
    if not res.economic_eligible:
        res.potential_savings += STANDARD_SETUP_FEE - ECONOMIC_SETUP_FEE

    return res
