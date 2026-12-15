from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
import re


@dataclass
class BomItem:
    refs: list[str]
    value: str
    footprint: str
    lcsc: str
    qty: int
    side: str = ""
    dnp: bool = False
    row_num: int = 0


_HEADER_ALIASES = {
    "refs": {"reference", "references", "designator", "designators", "ref", "refs", "part"},
    "value": {"value", "val", "comment", "partvalue"},
    "footprint": {"footprint", "package", "case", "pcbfootprint"},
    "lcsc": {"lcsc", "lcscpart", "lcscpart#", "lcsc#", "jlcpcb", "jlcpcbpart", "jlcpcbpart#", "jlc"},
    "mpn": {"mpn", "partnumber", "manufacturerpart", "mfrpart"},
    "qty": {"qty", "quantity", "count"},
    "side": {"side", "layer", "placement", "boardside"},
    "dnp": {"dnp", "dnf", "excludefrombom", "donotpopulate"},
}

_LCSC_RE = re.compile(r"\b(C\d{4,})\b", re.IGNORECASE)
_TRUTHY = {"1", "true", "yes", "y", "dnp", "dnf", "x"}


def _norm_header(raw: str) -> str:
    return re.sub(r"[^a-z0-9#]", "", raw.strip().lower())


def _norm_side(raw: str) -> str:
    val = raw.strip().lower()
    if not val:
        return ""
    if val in {"top", "t", "front", "f.cu", "f", "upper"}:
        return "top"
    if val in {"bottom", "bot", "b", "back", "b.cu", "lower"}:
        return "bottom"
    return val


def _extract_lcsc(raw: str) -> str:
    m = _LCSC_RE.search(raw.strip())
    return m.group(1).upper() if m else ""


def _parse_refs(raw: str) -> list[str]:
    return [r for r in re.split(r"[\s,;]+", raw.strip()) if r]


def _is_dnp(dnp_val: str, value: str) -> bool:
    if dnp_val.strip().lower() in _TRUTHY:
        return True
    v = value.strip().lower()
    return v in {"dnp", "dnf"} or "do not populate" in v


def parse_bom(path: Path) -> list[BomItem]:
    if path.suffix.lower() == ".kicad_sch":
        return parse_kicad_sch(path)
    return parse_csv(path)


def parse_csv(path: Path) -> list[BomItem]:
    text = path.read_text(encoding="utf-8-sig")
    if not text.strip():
        return []

    sample = "\n".join(text.splitlines()[:5])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel

    reader = csv.reader(text.splitlines(), dialect)
    headers = next(reader, None)
    if not headers:
        return []

    cols: dict[str, int] = {}
    for idx, h in enumerate(headers):
        key = _norm_header(h)
        for field, aliases in _HEADER_ALIASES.items():
            if key in aliases and field not in cols:
                cols[field] = idx

    if "refs" not in cols and "lcsc" not in cols:
        raise ValueError(f"Unrecognized BOM CSV headers in {path.name}: {headers}")

    items: list[BomItem] = []
    for row_num, row in enumerate(reader, start=2):
        if not any(cell.strip() for cell in row):
            continue

        def cell(name: str) -> str:
            idx = cols.get(name)
            return row[idx].strip() if idx is not None and idx < len(row) else ""

        refs = _parse_refs(cell("refs"))
        value = cell("value")
        footprint = cell("footprint")
        lcsc = _extract_lcsc(cell("lcsc")) or _extract_lcsc(cell("mpn"))
        side = _norm_side(cell("side"))
        dnp = _is_dnp(cell("dnp"), value)

        qty_raw = cell("qty")
        try:
            qty = int(qty_raw) if qty_raw else max(len(refs), 1)
        except ValueError:
            qty = max(len(refs), 1)

        items.append(
            BomItem(
                refs=refs or [f"ROW{row_num}"],
                value=value,
                footprint=footprint,
                lcsc=lcsc,
                qty=qty,
                side=side,
                dnp=dnp,
                row_num=row_num,
            )
        )

    return items


def _tokenize_sexpr(text: str) -> list[str]:
    tokens: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
        elif ch in "()":
            tokens.append(ch)
            i += 1
        elif ch == '"':
            buf: list[str] = []
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    i += 1
                buf.append(text[i])
                i += 1
            i += 1
            tokens.append("".join(buf))
        else:
            start = i
            while i < n and not text[i].isspace() and text[i] not in '()"':
                i += 1
            tokens.append(text[start:i])
    return tokens


def _parse_sexpr(text: str) -> list:
    tokens = _tokenize_sexpr(text)
    stack: list[list] = [[]]
    for tok in tokens:
        if tok == "(":
            node: list = []
            stack[-1].append(node)
            stack.append(node)
        elif tok == ")":
            if len(stack) > 1:
                stack.pop()
        else:
            stack[-1].append(tok)
    return stack[0][0] if stack[0] else []


def _find_instance_ref(node: list) -> str:
    # Iterative depth-first search: hostile schematics can nest thousands of levels deep.
    stack = [iter(node)]
    while stack:
        child = next(stack[-1], None)
        if child is None:
            stack.pop()
            continue
        if not isinstance(child, list) or not child:
            continue
        if child[0] == "reference" and len(child) >= 2 and isinstance(child[1], str):
            return child[1]
        stack.append(iter(child))
    return ""


def parse_kicad_sch(path: Path) -> list[BomItem]:
    tree = _parse_sexpr(path.read_text(encoding="utf-8"))
    if not tree or tree[0] != "kicad_sch":
        raise ValueError(f"Not a valid KiCad S-expression schematic: {path.name}")

    grouped: dict[tuple[str, str, str, str, bool], BomItem] = {}
    idx = 0

    for node in tree[1:]:
        if not isinstance(node, list) or not node or node[0] != "symbol":
            continue

        lib_id = ""
        in_bom = True
        dnp = False
        props: dict[str, str] = {}
        inst_ref = ""

        for child in node[1:]:
            if not isinstance(child, list) or not child:
                continue
            tag = child[0]
            if tag == "lib_id" and len(child) >= 2:
                lib_id = str(child[1])
            elif tag == "in_bom" and len(child) >= 2:
                in_bom = str(child[1]).lower() != "no"
            elif tag == "dnp" and len(child) >= 2:
                dnp = str(child[1]).lower() == "yes"
            elif tag == "property" and len(child) >= 3:
                props[_norm_header(str(child[1]))] = str(child[2])
            elif tag == "instances":
                inst_ref = _find_instance_ref(child)

        ref = inst_ref or props.get("reference", "")
        if not ref or ref.startswith("#") or lib_id.lower().startswith("power:"):
            continue

        value = props.get("value", "")
        footprint = props.get("footprint", "")
        lcsc = ""
        for k in ("lcsc", "lcscpart", "lcscpart#", "jlc", "jlcpcb", "jlcpcbpart", "jlcpcbpart#"):
            if k in props:
                lcsc = _extract_lcsc(props[k])
                if lcsc:
                    break
        side = _norm_side(props.get("side", "") or props.get("layer", ""))
        is_dnp = dnp or (not in_bom) or _is_dnp(props.get("dnp", ""), value)

        idx += 1
        key = (lcsc, value, footprint, side, is_dnp)
        if key in grouped:
            grouped[key].refs.append(ref)
            grouped[key].qty += 1
        else:
            grouped[key] = BomItem(
                refs=[ref],
                value=value,
                footprint=footprint,
                lcsc=lcsc,
                qty=1,
                side=side,
                dnp=is_dnp,
                row_num=idx,
            )

    return list(grouped.values())
