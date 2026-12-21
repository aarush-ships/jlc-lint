<p align="center"><img src="docs/logo.svg" width="112" height="112" alt="jlc-lint logo"></p>

<h1 align="center">jlc-lint</h1>

<p align="center"><strong>Catch JLCPCB Economic PCBA cost traps in your KiCad BOM before you check out.</strong></p>

<p align="center">
  <a href="https://github.com/aarush-ships/jlc-lint/actions/workflows/ci.yml"><img alt="Build" src="https://img.shields.io/github/actions/workflow/status/aarush-ships/jlc-lint/ci.yml?branch=main&color=1D4ED8&style=flat-square&label=build"></a>
  <a href="https://www.python.org/"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-1D4ED8?style=flat-square"></a>
  <a href="#install"><img alt="Zero dependencies" src="https://img.shields.io/badge/dependencies-zero-1D4ED8?style=flat-square"></a>
  <a href="#usage"><img alt="KiCad" src="https://img.shields.io/badge/works%20with-KiCad-1D4ED8?style=flat-square"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-1D4ED8?style=flat-square"></a>
</p>

<p align="center"><a href="#install">Install</a> · <a href="#usage">Usage</a> · <a href="#rule-codes">Rule codes</a> · <a href="#github-actions">CI setup</a></p>

---

Standalone, zero-dependency Python CLI linter that audits KiCad BOMs (`.csv`) and schematics (`.kicad_sch`) against **JLCPCB Economic PCBA** rules before checkout.

One accidental `0201` resistor or double-sided placement silently bumps an order from Economic to Standard PCBA, and every unoptimized Extended passive adds a `$3.00` feeder-loading fee. `jlc-lint` catches those traps locally or in CI and recommends in-stock **Basic / Preferred** drop-in swaps with exact dollar savings.

## Install

```bash
pip install -e .
```

Zero external runtime dependencies (Python 3.10+ stdlib only).

## Usage

```bash
# Audit a KiCad BOM CSV using the bundled offline catalog
jlc-lint check examples/sample_bom.csv

# Audit a KiCad schematic directly and fail CI on Economic PCBA disqualifiers
jlc-lint check hardware/main.kicad_sch --fail-on-error --format markdown

# Use a full local SQLite parts catalog (yaqwsx/jlcparts or CDFER schema)
jlc-lint check bom.csv --db jlcpcb-parts.sqlite

# Refresh a local SQLite cache from an http(s) feed (capped at 1 GiB by default)
jlc-lint sync https://example.com/jlcpcb-parts.csv -o jlcpcb-catalog.sqlite --max-bytes 500000000
```

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Lint ran; nothing tripped `--fail-on-error` / `--strict` |
| `1` | Lint ran and the BOM failed (`--fail-on-error` or `--strict`) |
| `2` | jlc-lint could not run: missing or unreadable input, bad catalog, blocked or failed `sync` |

`sync` only accepts `http://` and `https://` URLs, refuses hosts (and redirects) that resolve to link-local / cloud metadata addresses such as `169.254.169.254`, and only replaces the existing cache once the new one loads cleanly. LAN and localhost mirrors still work.

## Rule Codes

| Code | Severity | What It Catches |
|---|---|---|
| `E001` | ERROR | `Standard Only` part, `0201`/`01005`, or BGA silently forcing Standard PCBA (`+$17` setup) |
| `E002` | ERROR | Double-sided SMD placement (`top` + `bottom`) disqualifying Economic PCBA |
| `E003` | ERROR | BOM exceeds JLCPCB's 300-line Economic PCBA cap |
| `W001` | WARN | Extended part (`+$3.00` feeder fee) with automatic drop-in Basic/Preferred swap suggestions |
| `W002` | WARN | Duplicate LCSC part number split across multiple BOM rows (triggers JLCPCB untick bug) |
| `W003` | WARN | Out-of-stock or low-stock (`< 100 pcs`) part |
| `W004` | WARN | Missing LCSC part number on an active (non-DNP) component |

## GitHub Actions

```yaml
- uses: actions/checkout@v4
- uses: actions/setup-python@v5
  with:
    python-version: "3.12"
- run: pip install . && jlc-lint check hardware/bom.csv --fail-on-error --format markdown
```

## License

MIT

<!-- more-from-aarush-ships -->

---

<p align="center">
  Built by <a href="https://github.com/aarush-ships"><strong>Aarush Gupta</strong></a> · <a href="https://github.com/aarush-ships?tab=repositories">See all projects</a>
</p>

<p align="center"><sub><strong>Developer tools:</strong> <a href="https://github.com/aarush-ships/mcpfort">MCP Fort</a> · <a href="https://github.com/aarush-ships/branchaudit">BranchAudit</a><br><strong>Android apps:</strong> <a href="https://github.com/aarush-ships/monoalarm">MonoAlarm</a> · <a href="https://github.com/aarush-ships/monofocus">MonoFocus</a> · <a href="https://github.com/aarush-ships/MonoSpend">MonoSpend</a> · <a href="https://github.com/aarush-ships/shrinkjet">ShrinkJet</a> · <a href="https://github.com/aarush-ships/SplitSheet">SplitSheet</a><br><strong>Self-hosted:</strong> <a href="https://github.com/aarush-ships/partigo">PartiGo</a></sub></p>
