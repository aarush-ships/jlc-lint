import json
from pathlib import Path
import tempfile
import unittest

from jlc_lint.catalog import Catalog, init_sample_db
from jlc_lint.cli import main
from jlc_lint.parser import parse_bom
from jlc_lint.report import format_json, format_markdown
from jlc_lint.rules import lint_bom

ROOT = Path(__file__).resolve().parent.parent


class TestJlcLint(unittest.TestCase):
    def setUp(self) -> None:
        self.cat = Catalog.load()

    def test_resistance_units_are_case_sensitive(self) -> None:
        from jlc_lint.catalog import parse_resistance
        self.assertAlmostEqual(parse_resistance("10m"), 0.01)      # 10 milliohm shunt
        self.assertAlmostEqual(parse_resistance("2m2"), 0.0022)
        self.assertEqual(parse_resistance("1M"), 1e6)
        self.assertEqual(parse_resistance("1Meg"), 1e6)
        self.assertEqual(parse_resistance("4k7"), 4700.0)
        self.assertEqual(parse_resistance("4K7"), 4700.0)
        self.assertEqual(parse_resistance("100R"), 100.0)

    def test_unit_after_a_space_is_kept(self) -> None:
        from jlc_lint.catalog import parse_capacitance, parse_resistance
        self.assertAlmostEqual(parse_resistance("10 mohm"), 0.01)
        self.assertEqual(parse_resistance("10 MΩ"), 1e7)
        self.assertEqual(parse_resistance("10 kΩ"), 1e4)
        self.assertAlmostEqual(parse_resistance("10m 1%"), 0.01)
        self.assertAlmostEqual(parse_capacitance("100 nF"), 1e-7)
        self.assertEqual(parse_resistance("470"), 470.0)

    def test_sample_bom_catches_all_traps(self) -> None:
        items = parse_bom(ROOT / "examples" / "sample_bom.csv")
        res = lint_bom("sample_bom.csv", items, self.cat)
        codes = {f.code for f in res.findings}
        self.assertFalse(res.economic_eligible)
        self.assertIn("E001", codes)
        self.assertIn("W001", codes)
        self.assertIn("W002", codes)
        self.assertIn("W003", codes)
        self.assertIn("W004", codes)
        self.assertEqual(len(res.swaps), 3)
        self.assertAlmostEqual(res.potential_savings, 26.00)

    def test_double_sided_disqualifies_economic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "double.csv"
            p.write_text(
                "Designator,Value,Footprint,LCSC,Side\n"
                "R1,10k,R_0402,C25744,Top\n"
                "C1,100nF,C_0402,C1525,Bottom\n",
                encoding="utf-8",
            )
            res = lint_bom(str(p), parse_bom(p), self.cat)
            self.assertFalse(res.economic_eligible)
            self.assertIn("E002", {f.code for f in res.findings})

    def test_kicad_sch_parser(self) -> None:
        sch = """(kicad_sch (version 20231120)
          (symbol (lib_id "Device:R") (in_bom yes) (dnp no)
            (property "Reference" "R1")
            (property "Value" "10k")
            (property "Footprint" "Resistor_SMD:R_0402_1005Metric")
            (property "LCSC" "C100234")
          )
          (symbol (lib_id "power:GND") (in_bom no)
            (property "Reference" "#PWR01")
            (property "Value" "GND")
          )
        )"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "board.kicad_sch"
            p.write_text(sch, encoding="utf-8")
            items = parse_bom(p)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0].lcsc, "C100234")
            res = lint_bom(str(p), items, self.cat)
            self.assertEqual(len(res.swaps), 1)
            self.assertEqual(res.swaps[0].swap_lcsc, "C25744")

    def test_sqlite_roundtrip_and_reports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "cat.sqlite"
            count = init_sample_db(db_path)
            self.assertGreaterEqual(count, 30)
            cat = Catalog.load(db_path)
            res = lint_bom("sample", parse_bom(ROOT / "examples" / "sample_bom.csv"), cat)
            parsed = json.loads(format_json(res))
            self.assertEqual(parsed["economic_eligible"], False)
            md = format_markdown(res)
            self.assertIn("Recommended Basic/Preferred Swaps", md)

    def test_cli_fail_on_error(self) -> None:
        rc = main(["check", str(ROOT / "examples" / "sample_bom.csv"), "--format", "json", "--fail-on-error"])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
