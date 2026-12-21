from __future__ import annotations

import json
import re

from .rules import ECONOMIC_SETUP_FEE, STANDARD_SETUP_FEE, LintResult


_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_MD_SPECIAL = {"\\": "\\\\", "|": "\\|", "[": "\\[", "]": "\\]", "*": "\\*", "_": "\\_", "<": "&lt;", ">": "&gt;", "&": "&amp;", "`": "'"}


def _clean(raw: object) -> str:
    """Drop terminal control characters (ESC, BEL, CR, ...) that a hostile BOM could smuggle in."""
    return _CONTROL_RE.sub("", str(raw))


def _md(raw: object) -> str:
    """Escape BOM-derived text for a Markdown table cell (no table breakouts, HTML or links)."""
    return "".join(_MD_SPECIAL.get(ch, ch) for ch in _clean(raw))


def _code(raw: object) -> str:
    return _clean(raw).replace("`", "'")


def format_text(res: LintResult, use_color: bool = True) -> str:
    red = "\033[31m" if use_color else ""
    yel = "\033[33m" if use_color else ""
    grn = "\033[32m" if use_color else ""
    bold = "\033[1m" if use_color else ""
    dim = "\033[2m" if use_color else ""
    rst = "\033[0m" if use_color else ""

    tier_lbl = f"{grn}ECONOMIC ELIGIBLE{rst}" if res.economic_eligible else f"{red}FORCED TO STANDARD PCBA{rst}"
    total_fee = res.estimated_setup_fee + res.extended_fees

    lines = [
        f"{bold}jlc-lint{rst} {dim}{_clean(res.source)}{rst}",
        f"Status: {tier_lbl}  |  Active lines: {len(res.items)}  |  Errors: {res.error_count}  |  Warnings: {res.warning_count}",
        f"Estimated PCBA overhead: ${total_fee:.2f} (setup ${res.estimated_setup_fee:.2f} + {res.extended_count} Extended x $3.00 = ${res.extended_fees:.2f})",
        f"Recoverable savings: {grn}${res.potential_savings:.2f}{rst}",
        "",
    ]

    if not res.findings:
        lines.append(f"{grn}Clean BOM — no Economic PCBA traps or feeder fees found.{rst}")
        return "\n".join(lines)

    for f in res.findings:
        color = red if f.severity == "ERROR" else yel
        refs_s = _clean(",".join(f.refs[:5]) + ("..." if len(f.refs) > 5 else ""))
        loc = f" [{refs_s}]" if refs_s else ""
        lines.append(f"  {color}{f.severity:<5} {f.code}{rst}{loc}  {_clean(f.message)}")

    if res.swaps:
        lines.extend(["", f"{bold}Drop-In Basic/Preferred Swaps{rst}"])
        lines.append(f"  {'Refs':<14} {'Current':<10} {'Value':<8} {'Pkg':<6} {'Swap To':<10} {'Tier':<10} {'Stock':>9} {'Save':>7}")
        lines.append("  " + "-" * 80)
        for s in res.swaps:
            refs_s = _clean(",".join(s.refs))[:13]
            lines.append(
                f"  {refs_s:<14} {_clean(s.current_lcsc):<10} {_clean(s.value):<8} {_clean(s.package):<6} {s.swap_lcsc:<10} {s.swap_tier:<10} {s.swap_stock:>9,} ${s.savings:>6.2f}"
            )

    return "\n".join(lines)


def format_json(res: LintResult) -> str:
    payload = {
        "source": res.source,
        "active_lines": len(res.items),
        "economic_eligible": res.economic_eligible,
        "error_count": res.error_count,
        "warning_count": res.warning_count,
        "estimated_setup_fee": res.estimated_setup_fee,
        "economic_setup_fee": ECONOMIC_SETUP_FEE,
        "standard_setup_fee": STANDARD_SETUP_FEE,
        "extended_count": res.extended_count,
        "extended_fees": res.extended_fees,
        "potential_savings": res.potential_savings,
        "findings": [
            {
                "code": f.code,
                "severity": f.severity,
                "refs": f.refs,
                "lcsc": f.lcsc,
                "message": f.message,
                "cost_impact": f.cost_impact,
                "swap_lcsc": f.swap.lcsc if f.swap else None,
            }
            for f in res.findings
        ],
        "swaps": [
            {
                "refs": s.refs,
                "current_lcsc": s.current_lcsc,
                "value": s.value,
                "package": s.package,
                "swap_lcsc": s.swap_lcsc,
                "swap_tier": s.swap_tier,
                "swap_stock": s.swap_stock,
                "savings": s.savings,
            }
            for s in res.swaps
        ],
    }
    return json.dumps(payload, indent=2)


def format_markdown(res: LintResult) -> str:
    status = "Economic Eligible" if res.economic_eligible else "Forced to Standard PCBA"
    total_fee = res.estimated_setup_fee + res.extended_fees
    lines = [
        f"## `jlc-lint` Report — `{_code(res.source)}`",
        "",
        f"- **PCBA Tier:** {status}",
        f"- **Estimated Overhead:** `${total_fee:.2f}` (setup `${res.estimated_setup_fee:.2f}` + `{res.extended_count}` Extended × `$3.00`)",
        f"- **Recoverable Savings:** `${res.potential_savings:.2f}`",
        "",
    ]
    if res.findings:
        lines.extend(["| Severity | Code | Refs | Details |", "|---|---|---|---|"])
        for f in res.findings:
            refs_s = _md(", ".join(f.refs[:5])) or "—"
            lines.append(f"| {f.severity} | `{f.code}` | {refs_s} | {_md(f.message)} |")
        lines.append("")
    if res.swaps:
        lines.extend([
            "### Recommended Basic/Preferred Swaps",
            "",
            "| Refs | Current | Value | Pkg | Swap To | Tier | Stock | Savings |",
            "|---|---|---|---|---|---|---:|---:|",
        ])
        for s in res.swaps:
            lines.append(
                f"| {_md(', '.join(s.refs))} | `{_code(s.current_lcsc)}` | {_md(s.value)} | {_md(s.package)} | `{_code(s.swap_lcsc)}` | {_md(s.swap_tier)} | {s.swap_stock:,} | `${s.savings:.2f}` |"
            )
    return "\n".join(lines)
