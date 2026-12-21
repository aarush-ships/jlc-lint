from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import tempfile
import urllib.error
import urllib.parse
import urllib.request

# Default cap on a downloaded feed. The full jlcparts SQLite cache is a few hundred MB,
# so this leaves headroom while stopping a hostile or broken server from exhausting memory.
DEFAULT_MAX_FEED_BYTES = 1024 * 1024 * 1024

# Cloud/link-local metadata endpoints stay blocked for every feed URL, LAN mirrors included.
_BLOCKED_NETS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)


@dataclass
class Part:
    lcsc: str
    category: str
    mfr: str
    mpn: str
    package: str
    value: str
    tier: str
    stock: int
    price: float
    standard_only: bool = False
    description: str = ""


_PKG_RE = re.compile(r"\b(01005|0201|0402|0603|0805|1206|1210|2010|2512)\b")
_RES_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(meg|[rRkKmMgG])?(?:\s*(\d+))?\s*(?:ohm|ohms|Ω)?\s*$",
    re.IGNORECASE,
)
_CAP_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(p|n|u|µ|μ|m)?\s*f?\s*$",
    re.IGNORECASE,
)

# Case matters for resistors: "m" is milli (10m = 10 milliohm shunt) and "M" is mega.
# "meg" (any case, SPICE style) is also mega.
_RES_MULT = {"": 1.0, "r": 1.0, "R": 1.0, "k": 1e3, "K": 1e3, "m": 1e-3, "M": 1e6, "g": 1e9, "G": 1e9}
_CAP_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3}


def normalize_package(raw: str) -> str:
    s = raw.strip()
    if not s:
        return ""
    m = _PKG_RE.search(s.replace("_", " ").replace("-", " "))
    if m:
        return m.group(1)
    if ":" in s:
        s = s.split(":", 1)[1]
    return s.upper()


_NUM_SPACE_UNIT = re.compile(r"^(\d+(?:\.\d+)?)\s+(?=[a-zA-ZΩµμ])")


def _first_token(raw: str) -> str:
    """Return the value token, keeping a unit written after a space ("10 kΩ", "100 nF")."""
    s = _NUM_SPACE_UNIT.sub(r"\1", raw.strip())
    return s.split()[0] if s else ""


def parse_resistance(raw: str) -> float | None:
    token = _first_token(raw)
    if not token:
        return None
    m = _RES_RE.match(token)
    if not m:
        return None
    num_s, mult_s, frac_s = m.group(1), (m.group(2) or ""), m.group(3)
    if mult_s.lower() == "meg":
        mult_s = "M"
    val = float(f"{num_s}.{frac_s}") if (frac_s and "." not in num_s) else float(num_s)
    return val * _RES_MULT[mult_s]


def parse_capacitance(raw: str) -> float | None:
    token = _first_token(raw)
    if not token:
        return None
    m = _CAP_RE.match(token)
    if not m or not m.group(2):
        return None
    val = float(m.group(1))
    mult = _CAP_MULT.get(m.group(2).lower())
    return val * mult if mult is not None else None


def detect_component_class(refs: list[str], category: str, value: str, footprint: str) -> str:
    cat = category.lower()
    fp = footprint.lower()
    if "capacitor" in cat or re.search(r"(?:^|[:/])c_", fp):
        return "C"
    if "resistor" in cat or re.search(r"(?:^|[:/])r_", fp):
        return "R"
    if refs:
        head = re.match(r"([A-Za-z]+)", refs[0])
        if head:
            prefix = head.group(1).upper()
            if prefix in {"R", "C"}:
                return prefix
    if parse_capacitance(value) is not None:
        return "C"
    return ""


def _values_equal(cls: str, a: str, b: str) -> bool:
    if cls == "R":
        va, vb = parse_resistance(a), parse_resistance(b)
    elif cls == "C":
        va, vb = parse_capacitance(a), parse_capacitance(b)
    else:
        return False
    if va is None or vb is None:
        return False
    if va == 0 and vb == 0:
        return True
    denom = max(abs(va), abs(vb), 1e-18)
    return abs(va - vb) / denom <= 1e-3


def default_catalog_path() -> Path:
    return Path(__file__).resolve().parent / "data" / "sample_catalog.json"


class Catalog:
    def __init__(self, parts: list[Part]) -> None:
        self._by_lcsc: dict[str, Part] = {p.lcsc.upper(): p for p in parts}
        self._parts = list(self._by_lcsc.values())

    @classmethod
    def load(cls, path: Path | None = None) -> Catalog:
        target = path or default_catalog_path()
        if not target.exists():
            raise FileNotFoundError(f"Catalog file not found: {target}")
        if target.suffix.lower() in {".sqlite", ".sqlite3", ".db"}:
            return cls._load_sqlite(target)
        return cls._load_json(target)

    @classmethod
    def _load_json(cls, path: Path) -> Catalog:
        raw = json.loads(path.read_text(encoding="utf-8"))
        rows = raw["parts"] if isinstance(raw, dict) else raw
        parts = [
            Part(
                lcsc=str(r["lcsc"]).upper(),
                category=str(r.get("category", "")),
                mfr=str(r.get("mfr", "")),
                mpn=str(r.get("mpn", "")),
                package=str(r.get("package", "")),
                value=str(r.get("value", "")),
                tier=str(r.get("tier", "Extended")),
                stock=int(r.get("stock", 0)),
                price=float(r.get("price", 0.0)),
                standard_only=bool(r.get("standard_only", False)),
                description=str(r.get("description", "")),
            )
            for r in rows
        ]
        return cls(parts)

    @classmethod
    def _load_sqlite(cls, path: Path) -> Catalog:
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "parts" in tables:
                rows = conn.execute("SELECT * FROM parts").fetchall()
                parts = [
                    Part(
                        lcsc=str(r["lcsc"]).upper(),
                        category=str(r["category"] or ""),
                        mfr=str(r["mfr"] or ""),
                        mpn=str(r["mpn"] or ""),
                        package=str(r["package"] or ""),
                        value=str(r["value"] or ""),
                        tier=str(r["tier"] or "Extended"),
                        stock=int(r["stock"] or 0),
                        price=float(r["price"] or 0.0),
                        standard_only=bool(r["standard_only"]),
                        description=str(r["description"] or ""),
                    )
                    for r in rows
                ]
                return cls(parts)
            if "components" in tables:
                return cls(_read_jlcparts_sqlite(conn))
            raise ValueError(f"Unsupported SQLite schema in {path.name}: {sorted(tables)}")
        finally:
            conn.close()

    def get(self, lcsc: str) -> Part | None:
        return self._by_lcsc.get(lcsc.strip().upper())

    def find_basic_swap(
        self,
        comp_class: str,
        value: str,
        package: str,
        min_stock: int = 1000,
    ) -> Part | None:
        if comp_class not in {"R", "C"} or not value:
            return None
        target_pkg = normalize_package(package)
        if not target_pkg:
            return None

        candidates: list[Part] = []
        for p in self._parts:
            if p.tier not in {"Basic", "Preferred"} or p.standard_only:
                continue
            if p.stock <= min_stock:
                continue
            if normalize_package(p.package) != target_pkg:
                continue
            p_cls = detect_component_class([], p.category, p.value, p.package)
            if p_cls != comp_class:
                continue
            if _values_equal(comp_class, value, p.value):
                candidates.append(p)

        if not candidates:
            return None
        candidates.sort(key=lambda p: (0 if p.tier == "Basic" else 1, p.price, -p.stock))
        return candidates[0]

    def __len__(self) -> int:
        return len(self._parts)


def _extract_jlcparts_price(raw_price: object) -> float:
    if isinstance(raw_price, (int, float)):
        return float(raw_price)
    if not raw_price:
        return 0.0
    try:
        tiers = json.loads(str(raw_price))
        if isinstance(tiers, list) and tiers:
            return float(tiers[0].get("price", 0.0))
    except (ValueError, TypeError, AttributeError):
        pass
    return 0.0


def _read_jlcparts_sqlite(conn: sqlite3.Connection) -> list[Part]:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(components)").fetchall()}
    has_cats = (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='categories'").fetchone()
        is not None
    )
    if has_cats and "category_id" in cols:
        sql = "SELECT c.*, cat.category AS cat_name FROM components c LEFT JOIN categories cat ON c.category_id = cat.id"
    else:
        sql = "SELECT c.*, '' AS cat_name FROM components c"

    parts: list[Part] = []
    for r in conn.execute(sql).fetchall():
        lcsc_raw = str(r["lcsc"])
        lcsc = lcsc_raw.upper() if lcsc_raw.upper().startswith("C") else f"C{lcsc_raw}"
        is_basic = bool(r["basic"]) if "basic" in cols else False
        is_pref = bool(r["preferred"]) if "preferred" in cols else False
        tier = "Basic" if is_basic else ("Preferred" if is_pref else "Extended")
        desc = str(r["description"] or "") if "description" in cols else ""
        pkg = str(r["package"] or "") if "package" in cols else ""
        parts.append(
            Part(
                lcsc=lcsc,
                category=str(r["cat_name"] or ""),
                mfr=str(r["mfr"] or "") if "mfr" in cols else "",
                mpn=str(r["mfr"] or "") if "mfr" in cols else "",
                package=pkg,
                value=_infer_value_from_desc(desc),
                tier=tier,
                stock=int(r["stock"] or 0) if "stock" in cols else 0,
                price=_extract_jlcparts_price(r["price"]) if "price" in cols else 0.0,
                standard_only=("0201" in pkg or "01005" in pkg or "bga" in pkg.lower()),
                description=desc,
            )
        )
    return parts


def _infer_value_from_desc(desc: str) -> str:
    for tok in desc.replace(",", " ").split():
        if parse_capacitance(tok) is not None:
            return tok
        if re.search(r"[rRkKmMΩ]", tok) and parse_resistance(tok) is not None:
            return tok
    return ""


def write_sqlite_catalog(parts: list[Part], dest: Path) -> int:
    return _atomic_replace(dest, lambda tmp: _write_sqlite(parts, tmp))


def _write_sqlite(parts: list[Part], dest: Path) -> int:
    if dest.exists():
        dest.unlink()
    conn = sqlite3.connect(str(dest))
    try:
        conn.execute(
            """
            CREATE TABLE parts (
                lcsc TEXT PRIMARY KEY,
                category TEXT,
                mfr TEXT,
                mpn TEXT,
                package TEXT,
                value TEXT,
                tier TEXT,
                stock INTEGER,
                price REAL,
                standard_only INTEGER,
                description TEXT
            )
            """
        )
        conn.executemany(
            """
            INSERT OR REPLACE INTO parts
            (lcsc, category, mfr, mpn, package, value, tier, stock, price, standard_only, description)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    p.lcsc, p.category, p.mfr, p.mpn, p.package, p.value,
                    p.tier, p.stock, p.price, int(p.standard_only), p.description,
                )
                for p in parts
            ],
        )
        conn.commit()
        return len(parts)
    finally:
        conn.close()


def init_sample_db(dest: Path) -> int:
    cat = Catalog.load(default_catalog_path())
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.suffix.lower() in {".sqlite", ".sqlite3", ".db"}:
        return write_sqlite_catalog(cat._parts, dest)
    dest.write_text(json.dumps({"parts": [asdict(p) for p in cat._parts]}, indent=2) + "\n", encoding="utf-8")
    return len(cat)


def _is_blocked_ip(raw: str) -> bool:
    ip = ipaddress.ip_address(raw.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in net for net in _BLOCKED_NETS)


def _check_feed_url(url: str) -> None:
    """Allow only http(s) feeds whose host does not resolve to a metadata/link-local address."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() not in {"http", "https"}:
        raise ValueError(f"Unsupported feed URL scheme {parts.scheme!r}: only http and https are allowed")
    host = parts.hostname
    if not host:
        raise ValueError(f"Feed URL has no host: {url}")
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme.lower() == "https" else 80))
    except socket.gaierror as exc:
        raise ValueError(f"Cannot resolve feed host {host!r}: {exc}") from exc
    for info in infos:
        if _is_blocked_ip(info[4][0]):
            raise ValueError(f"Feed host {host!r} resolves to blocked link-local/metadata address {info[4][0]}")


class _CheckedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        _check_feed_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(url: str, timeout: int, max_bytes: int) -> bytes:
    _check_feed_url(url)
    opener = urllib.request.build_opener(_CheckedRedirectHandler())
    req = urllib.request.Request(url, headers={"User-Agent": "jlc-lint/0.1.0"})
    with opener.open(req, timeout=timeout) as resp:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Feed exceeds the {max_bytes:,}-byte limit (raise it with --max-bytes)")
            chunks.append(chunk)
    return b"".join(chunks)


def _atomic_replace(dest: Path, build) -> int:
    """Build the catalog in a temp file next to dest and only replace dest once it loads cleanly."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".sqlite.tmp", dir=dest.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        build(tmp)
        n = len(Catalog._load_sqlite(tmp))
        os.replace(tmp, dest)
        return n
    finally:
        if tmp.exists():
            tmp.unlink()


def sync_catalog(url: str, dest: Path, timeout: int = 30, max_bytes: int = DEFAULT_MAX_FEED_BYTES) -> int:
    data = _download(url, timeout, max_bytes)

    if data[:16].startswith(b"SQLite format 3"):
        return _atomic_replace(dest, lambda tmp: tmp.write_bytes(data))

    text = data.decode("utf-8-sig")
    parts = _parse_feed_text(text)
    return _atomic_replace(dest, lambda tmp: _write_sqlite(parts, tmp))


def _parse_feed_text(text: str) -> list[Part]:
    if text.lstrip().startswith(("{", "[")):
        raw = json.loads(text)
        rows = raw["parts"] if isinstance(raw, dict) else raw
        return [
            Part(
                lcsc=str(r["lcsc"]).upper(),
                category=str(r.get("category", "")),
                mfr=str(r.get("mfr", "")),
                mpn=str(r.get("mpn", "")),
                package=str(r.get("package", "")),
                value=str(r.get("value", "")),
                tier=str(r.get("tier", "Extended")),
                stock=int(r.get("stock", 0)),
                price=float(r.get("price", 0.0)),
                standard_only=bool(r.get("standard_only", False)),
                description=str(r.get("description", "")),
            )
            for r in rows
        ]

    reader = csv.DictReader(io.StringIO(text))
    parts = []
    for r in reader:
        lcsc = (r.get("LCSC Part") or r.get("lcsc") or "").strip().upper()
        if not lcsc:
            continue
        lib_type = (r.get("Library Type") or r.get("tier") or "Extended").strip()
        pkg = (r.get("Package") or r.get("package") or "").strip()
        desc = (r.get("Description") or r.get("description") or "").strip()
        stock_s = (r.get("Stock") or r.get("stock") or "0").strip()
        price_s = (r.get("Price") or r.get("price") or "0").strip()
        parts.append(
            Part(
                lcsc=lcsc,
                category=(r.get("First Category") or r.get("category") or "").strip(),
                mfr=(r.get("Manufacturer") or r.get("mfr") or "").strip(),
                mpn=(r.get("MFR.Part") or r.get("mpn") or "").strip(),
                package=pkg,
                value=(r.get("Value") or r.get("value") or _infer_value_from_desc(desc)).strip(),
                tier=lib_type if lib_type in {"Basic", "Preferred", "Extended"} else "Extended",
                stock=int(float(stock_s)) if stock_s else 0,
                price=_extract_jlcparts_price(price_s),
                standard_only=("0201" in pkg or "01005" in pkg or "bga" in pkg.lower()),
                description=desc,
            )
        )
    return parts
