"""multibit_census on the hand-written fixture, against report_lib and SYN-802 text in
the form boson prints them."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1] / "scripts" / "multibit"
FIXTURE = HERE / "fixtures" / "mb_fixture.lib"
sys.path.insert(0, str(SCRIPTS))
import multibit_census as mc  # noqa: E402

REPORT_LIB = """Attributes: s - sequential, c - integrated clock gate, d - dont_use, t - dont_touch, p - pad

Library: mb_fixture
  Cells: 9 (8 sequential, 2 dont_use)

Cell   Area     Pins  Attributes
--------------------------------
DFF    5.0000   3     s
DFFR   5.5000   4     s
INV    1.0000   2
LAT    4.0000   2     s
MB2    9.0000   5     sd
MB2FF  9.8000   1     s
MB2ST  9.5000   3
MB8    34.0000  1     sd
SDFF   6.0000   5     s
"""

BANKING = """Information: Would bank 12 of 23 flops into 5 multi-bit cells (4 x 2-bit, 1 x 4-bit); 11 stay single-bit; the design is unchanged (-report_only). (SYN-802)
  library bank widths: mission none; scan 2
  library declares 2 other multi-bit cell(s) this pass cannot use:
    1 cell(s), width(s) 2 — multi-bit statetable cell, not an ff_bank; not modeled: MB2ST
    1 cell(s), width(s) 8 — dont_use / dont_touch / macro: MB8
  left single-bit:
    3 plain D flop; library multi-bit cells are scan — use `compile -scan`
    2 no flavor-compatible multi-bit bank cell
  flop area: 73.00 -> 59.00 um^2
Warning: 1 scan bank(s) on 'MB2SDFR' (1) have per-bit SI. (SYN-803)
"""


class Census(unittest.TestCase):
    def setUp(self):
        self.cells = {c["cell"]: c for c in mc.census([FIXTURE])["cells"]}

    def test_each_register_model_is_recognised(self):
        got = {n: (c["model"], c["width"]) for n, c in self.cells.items()}
        self.assertEqual(got, {
            "DFF": ("ff", 1), "DFFR": ("ff", 1), "SDFF": ("ff", 1),
            "MB2": ("ff_bank", 2), "MB4S": ("ff_bank", 4), "MB8": ("ff_bank", 8),
            "MB2ST": ("statetable", 2), "MB2FF": ("ff groups", 2),
        })

    def test_flavor_comes_from_the_cell(self):
        c = self.cells
        self.assertTrue(c["SDFF"]["scan"] and c["MB4S"]["scan"] and not c["MB2"]["scan"])
        self.assertTrue(c["DFFR"]["clear"] and not c["DFF"]["clear"])
        self.assertTrue(c["MB8"]["falling_edge"] and c["MB8"]["dont_use"])

    def test_flavors_list_only_usable_banks(self):
        fl = {f["flavor"]: f["ff_bank_widths"] for f in mc.flavors(list(self.cells.values()))}
        self.assertEqual(fl["non-scan, no async, rising edge"], [2])
        self.assertEqual(fl["non-scan, clear, rising edge"], [])
        self.assertEqual(fl["scan, no async, rising edge"], [4])


class AgainstBoson(unittest.TestCase):
    def setUp(self):
        self.cells = mc.census([FIXTURE])["cells"]

    def test_report_lib_rows_are_read(self):
        rl = mc.parse_report_lib(REPORT_LIB)["mb_fixture"]
        self.assertEqual(len(rl), 9)
        self.assertEqual((rl["MB2"], rl["INV"]), ({"sd"}, {""}))

    def test_a_failed_report_lib_is_not_an_empty_library(self):
        self.assertIsNone(mc.parse_report_lib("NOT RUN: invalid command name \"report_lib\"\n"))
        f = mc.check(self.cells, None, None)
        self.assertFalse(any(x.startswith("NOT LOADED") for x in f))

    def test_same_cell_name_in_two_libraries_is_looked_up_by_library(self):
        other = REPORT_LIB.replace("Library: mb_fixture", "Library: other_lib").replace(
            "MB2    9.0000   5     sd", "MB2    9.0000   5     s").replace(
            "MB8    34.0000  1     sd", "MB8    34.0000  1     s")
        for text in (REPORT_LIB + "\n" + other, other + "\n" + REPORT_LIB):
            f = mc.check(self.cells, mc.parse_report_lib(text), None)
            self.assertTrue(any(x.startswith("DONT_USE IN SESSION: MB2 ") for x in f), f)
        twice = REPORT_LIB + "\n" + REPORT_LIB.replace("MB2    9.0000   5     sd", "MB2    9.0000   5     s")
        f = mc.check(self.cells, mc.parse_report_lib(twice), None)
        self.assertTrue(any(x.startswith("AMBIGUOUS IN REPORT: MB2 ") for x in f), f)
        # One of the two rows leaves MB2 usable, so its width still counts as wanted.
        f = mc.check(self.cells, mc.parse_report_lib(twice), mc.parse_banking(BANKING))
        self.assertTrue(any(x.startswith("WIDTH NOT USABLE") and "non-scan ff_bank cells of 2 bits" in x for x in f), f)

    def test_a_library_missing_from_the_report_is_not_loaded(self):
        other = mc.parse_report_lib(REPORT_LIB.replace("Library: mb_fixture", "Library: other_lib"))
        f = mc.check(self.cells, other, None)
        self.assertTrue(any(x.startswith("NOT LOADED: MB2 ") for x in f), f)

    def test_no_banks_seen_needs_an_ff_bank_in_the_files(self):
        none = mc.parse_banking(
            "Information: Would bank 0 of 4 flops; the design is unchanged (-report_only). (SYN-802)\n"
            "  library declares no multi-bit ff_bank cells at all\n")
        self.assertTrue(none["no_ff_bank_cells"])
        only_other = [c for c in self.cells if c["model"] != "ff_bank"]
        self.assertFalse(any(x.startswith("NO BANKS SEEN") for x in mc.check(only_other, None, none)))
        self.assertTrue(any(x.startswith("NO BANKS SEEN") for x in mc.check(self.cells, None, none)))

    def test_parenthesised_clock_is_the_same_edge(self):
        import copy
        from shape_census import read_tree
        lib = read_tree(mc.read_text(FIXTURE)).children[0]
        cell = copy.deepcopy(next(g for g in lib.children if g.head == "cell" and g.args[0] == "MB8"))
        bank = next(g for g in cell.children if g.head == "ff_bank")
        bank.attrs["clocked_on"] = "(" + bank.attrs["clocked_on"].strip('"') + ")"
        self.assertTrue(mc.cell_info(cell, "l", FIXTURE)["falling_edge"])

    def test_banking_summary_is_read(self):
        b = mc.parse_banking("some log line\n" + BANKING)
        self.assertEqual((b["mission_widths"], b["scan_widths"]), ([], [2]))
        self.assertEqual(len(b["cannot_use"]), 2)
        self.assertEqual(len(b["left_single_bit"]), 2)
        self.assertIsNone(mc.parse_banking("no summary here\n"))

    def test_findings_name_what_boson_does_not_use(self):
        f = mc.check(self.cells, mc.parse_report_lib(REPORT_LIB), mc.parse_banking(BANKING))
        kinds = [x.split(":")[0] for x in f]
        self.assertEqual(kinds.count("NOT LOADED"), 1)                 # MB4S is absent from report_lib
        self.assertTrue(any(x.startswith("NOT SEQUENTIAL IN BOSON: MB2ST") for x in f))
        self.assertTrue(any(x.startswith("DONT_USE IN SESSION: MB2 ") for x in f))
        self.assertFalse(any(x.startswith("DONT_USE IN SESSION: MB8") for x in f))   # the library bans MB8
        self.assertTrue(any(x.startswith("WIDTH NOT USABLE") and "scan ff_bank cells of 4 bits" in x for x in f))
        self.assertFalse(any("non-scan ff_bank cells" in x for x in f))              # MB2 is banned in session
        self.assertEqual(kinds.count("CANNOT USE"), 2)
        self.assertEqual(kinds.count("NOT AN FF_BANK"), 2)

    def test_cli_writes_a_name_free_summary(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "lib.rpt").write_text(REPORT_LIB)
            (d / "banking.rpt").write_text(BANKING)
            r = subprocess.run([sys.executable, str(SCRIPTS / "multibit_census.py"), str(FIXTURE),
                                "--report-lib", str(d / "lib.rpt"), "--boson-log", str(d / "banking.rpt"),
                                "--out", str(d)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("NOT LOADED: MB4S", r.stdout)
            summary = (d / "multibit_summary.json").read_text()
            boson = json.loads(summary)["boson"]
            self.assertEqual((boson["cannot_use_cells"], boson["left_single_bit_flops"],
                              boson["left_single_bit_reasons"]), (2, 5, 2))
            for name in list(mc.parse_report_lib(REPORT_LIB)["mb_fixture"]) + ["MB4S", "mb_fixture"]:
                self.assertNotIn(f'"{name}"', summary)
            self.assertNotIn("MB2ST", summary)

    def test_census_alone_exits_zero(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, str(SCRIPTS / "multibit_census.py"), str(FIXTURE), "--out", d],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("NOT AN FF_BANK", r.stdout)


if __name__ == "__main__":
    unittest.main()
