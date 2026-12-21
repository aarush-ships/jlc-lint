from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from . import __version__
from .catalog import DEFAULT_MAX_FEED_BYTES, Catalog, init_sample_db, sync_catalog
from .parser import parse_bom
from .report import format_json, format_markdown, format_text
from .rules import lint_bom


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jlc-lint", description="KiCad-to-JLCPCB Economic PCBA pre-flight cost linter")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    chk = sub.add_parser("check", help="Audit a KiCad BOM CSV or .kicad_sch file")
    chk.add_argument("input", type=Path, help="Path to BOM .csv or .kicad_sch")
    chk.add_argument("--db", type=Path, default=None, help="Path to JSON or SQLite parts catalog")
    chk.add_argument("--format", choices=["text", "json", "markdown"], default="text")
    chk.add_argument("--no-color", action="store_true")
    chk.add_argument("--fail-on-error", action="store_true", help="Exit 1 on E001-E003 errors")
    chk.add_argument("--strict", action="store_true", help="Exit 1 on any error or warning")

    init_p = sub.add_parser("init-sample-db", help="Export bundled sample catalog to JSON or SQLite")
    init_p.add_argument("output", type=Path, help="Output .json or .sqlite path")

    sync_p = sub.add_parser("sync", help="Download a JLCPCB parts CSV/JSON/SQLite feed into local SQLite cache")
    sync_p.add_argument("url", help="Feed URL (CSV, JSON, or SQLite)")
    sync_p.add_argument("-o", "--output", type=Path, default=Path("jlcpcb-catalog.sqlite"))
    sync_p.add_argument(
        "--max-bytes", type=int, default=DEFAULT_MAX_FEED_BYTES,
        help=f"Abort if the feed is larger than this many bytes (default {DEFAULT_MAX_FEED_BYTES:,})",
    )

    return p


EXIT_LINT_FAILED = 1
EXIT_TOOL_ERROR = 2


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, json.JSONDecodeError, UnicodeDecodeError) as exc:
        # Exit 2 for "could not run", so CI can tell it apart from exit 1 "BOM failed the lint".
        print(f"jlc-lint: error: {exc}", file=sys.stderr)
        return EXIT_TOOL_ERROR


def _run(args: argparse.Namespace) -> int:

    if args.cmd == "init-sample-db":
        n = init_sample_db(args.output)
        print(f"Wrote {n} parts to {args.output}")
        return 0

    if args.cmd == "sync":
        n = sync_catalog(args.url, args.output, max_bytes=args.max_bytes)
        print(f"Synced {n} parts to {args.output}")
        return 0

    items = parse_bom(args.input)
    catalog = Catalog.load(args.db)
    res = lint_bom(str(args.input), items, catalog)

    if args.format == "json":
        print(format_json(res))
    elif args.format == "markdown":
        print(format_markdown(res))
    else:
        print(format_text(res, use_color=(not args.no_color and sys.stdout.isatty())))

    if args.strict and (res.error_count > 0 or res.warning_count > 0):
        return EXIT_LINT_FAILED
    if args.fail_on_error and res.error_count > 0:
        return EXIT_LINT_FAILED
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
