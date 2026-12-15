"""Regression tests for the security/reliability hardening pass."""
from __future__ import annotations

import contextlib
import http.server
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest

from jlc_lint import catalog as catalog_mod
from jlc_lint.catalog import Catalog, init_sample_db, sync_catalog
from jlc_lint.cli import main
from jlc_lint.parser import BomItem, parse_bom
from jlc_lint.report import format_markdown, format_text
from jlc_lint.rules import lint_bom

SAMPLE_JSON = json.dumps({"parts": [{"lcsc": "C1", "tier": "Basic", "stock": 5, "price": 0.1}]})


class _Handler(http.server.BaseHTTPRequestHandler):
    routes: dict = {}

    def do_GET(self) -> None:  # noqa: N802
        status, headers, body = self.routes.get(self.path, (404, {}, b""))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a) -> None:
        pass


@contextlib.contextmanager
def serve(routes: dict):
    _Handler.routes = routes
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join()


class TestSyncHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_sync_rejects_file_scheme(self) -> None:
        src = self.dir / "local.json"
        src.write_text(SAMPLE_JSON, encoding="utf-8")
        with self.assertRaises(ValueError):
            sync_catalog(src.resolve().as_uri(), self.dir / "out.sqlite")
        self.assertFalse((self.dir / "out.sqlite").exists())

    def test_sync_blocks_cloud_metadata_ip(self) -> None:
        with self.assertRaisesRegex(ValueError, "blocked"):
            sync_catalog("http://169.254.169.254/latest/meta-data/", self.dir / "out.sqlite", timeout=1)

    def test_sync_blocks_redirect_to_metadata(self) -> None:
        routes = {"/feed.json": (302, {"Location": "http://169.254.169.254/latest/"}, b"")}
        with serve(routes) as base:
            with self.assertRaisesRegex(ValueError, "blocked"):
                sync_catalog(f"{base}/feed.json", self.dir / "out.sqlite", timeout=1)

    def test_sync_allows_local_mirror(self) -> None:
        routes = {"/feed.json": (200, {}, SAMPLE_JSON.encode())}
        with serve(routes) as base:
            n = sync_catalog(f"{base}/feed.json", self.dir / "out.sqlite")
        self.assertEqual(n, 1)

    def test_sync_enforces_size_cap(self) -> None:
        routes = {"/big.json": (200, {}, b"[" + b" " * 4096 + b"]")}
        with serve(routes) as base:
            with self.assertRaisesRegex(ValueError, "exceeds"):
                sync_catalog(f"{base}/big.json", self.dir / "out.sqlite", max_bytes=1024)

    def test_failed_sync_keeps_existing_cache(self) -> None:
        dest = self.dir / "cache.sqlite"
        init_sample_db(dest)
        before = len(Catalog.load(dest))
        routes = {"/bad.db": (200, {}, b"SQLite format 3\x00" + b"\x00" * 64)}
        with serve(routes) as base:
            with self.assertRaises(Exception):
                sync_catalog(f"{base}/bad.db", dest)
        self.assertEqual(len(Catalog.load(dest)), before)
        self.assertEqual(list(self.dir.iterdir()), [dest], "temp files must be cleaned up")


class TestReportEscaping(unittest.TestCase):
    def _res(self, value: str):
        items = [BomItem(refs=["R1"], value=value, footprint="R_0603", lcsc="", qty=1)]
        return lint_bom("evil.csv", items, Catalog.load())

    def test_markdown_escapes_pipes_and_html(self) -> None:
        md = format_markdown(self._res("10k | <img src=x onerror=alert(1)>"))
        row = next(line for line in md.splitlines() if "E00" in line or "Missing LCSC" in line)
        self.assertNotIn("<img", md)
        # 4 columns -> 5 unescaped pipes
        unescaped = row.replace("\\|", "")
        self.assertEqual(unescaped.count("|"), 5, row)

    def test_text_strips_terminal_escapes(self) -> None:
        out = format_text(self._res("10k\x1b]52;c;ZXZpbA==\x07\x1b[2J"), use_color=False)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)


class TestCliExitCodes(unittest.TestCase):
    def test_missing_input_exits_2_without_traceback(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = main(["check", "/nonexistent/bom.csv"])
        self.assertEqual(rc, 2)
        self.assertIn("jlc-lint: error:", err.getvalue())

    def test_bad_headers_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bom.csv"
            p.write_text("foo,bar\n1,2\n", encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = main(["check", str(p)])
        self.assertEqual(rc, 2)

    def test_deeply_nested_schematic_does_not_crash(self) -> None:
        depth = 5000
        sch = '(kicad_sch (symbol (lib_id "Device:R") (instances ' + "(x " * depth + ")" * depth + ")))"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "deep.kicad_sch"
            p.write_text(sch, encoding="utf-8")
            self.assertEqual(parse_bom(p), [])


if __name__ == "__main__":
    unittest.main()
