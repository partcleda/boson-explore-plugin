import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "diff_tables.py"
sys.path.insert(0, str(SCRIPT.parent))
import diff_tables  # noqa: E402


def _write_csv(path: Path, header: list[str], rows: list[list[object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else v for v in r])


def _write_run(
    root: Path,
    *,
    design: str = "demo_top",
    paths: list[list[object]],
    points: list[list[object]] | None = None,
    cells: list[list[object]] | None = None,
    manifest: dict[str, object] | None = None,
    manifest_extra: dict[str, object] | None = None,
    write_schema: bool = True,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if manifest is None:
        manifest = {
            "design": design,
            "format": "csv",
            "timing": "current",
            "provenance": True,
            "path_max_paths": 200,
            "path_delay_type": "max",
        }
    if manifest_extra:
        manifest = {**manifest, **manifest_extra}
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    schema_rows = [
        ["paths", "path_id", "uint32", "", ""],
        ["paths", "check", "string", "", ""],
        ["paths", "startpoint", "string", "", ""],
        ["paths", "endpoint", "string", "", ""],
        ["paths", "path_group", "string", "", ""],
        ["paths", "slack_ps", "float32", "ps", ""],
    ]
    if points is not None:
        schema_rows.extend(
            [
                ["path_points", "path_id", "uint32", "", ""],
                ["path_points", "seq", "uint32", "", ""],
                ["path_points", "pin_id", "uint32", "", ""],
                ["path_points", "cell_id", "uint32", "", ""],
                ["path_points", "rtl_origin", "string", "", ""],
            ]
        )
    if cells is not None:
        schema_rows.extend(
            [
                ["cells", "cell_id", "uint32", "", ""],
                ["cells", "name", "string", "", ""],
                ["cells", "area_um2", "float32", "um2", ""],
                ["cells", "rtl_origin", "string", "", ""],
                ["cells", "rtl_instance", "string", "", ""],
                ["cells", "inserted_by", "string", "", ""],
                ["cells", "datapath_block", "string", "", ""],
            ]
        )
    if write_schema:
        _write_csv(
            root / "schema.csv",
            ["table", "column", "type", "unit", "description"],
            schema_rows,
        )
    _write_csv(
        root / "paths.csv",
        ["path_id", "check", "startpoint", "endpoint", "path_group", "slack_ps"],
        paths,
    )
    if points is not None:
        _write_csv(
            root / "path_points.csv",
            ["path_id", "seq", "pin_id", "cell_id", "rtl_origin"],
            points,
        )
    if cells is not None:
        _write_csv(
            root / "cells.csv",
            [
                "cell_id",
                "name",
                "area_um2",
                "rtl_origin",
                "rtl_instance",
                "inserted_by",
                "datapath_block",
            ],
            cells,
        )
    return root


class DiffTablesTests(unittest.TestCase):
    def test_wns_tns_endpoints_and_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            base = _write_run(
                tmp / "base",
                paths=[
                    [0, "setup", "r_a/CK", "r_out0/D", "CLK", -450.0],
                    [1, "setup", "r_b/CK", "r_out1/D", "CLK", -150.0],
                    [2, "setup", "r_c/CK", "r_gone/D", "CLK", -50.0],
                ],
                points=[
                    [0, 0, 10, 0, "alu.sv:42"],
                    [1, 0, 11, 1, "mux.sv:18"],
                    [2, 0, 12, 1, "mux.sv:18"],
                ],
                cells=[
                    [0, "u_alu/add0", 12.5, "alu.sv:42", "u_alu", None, "ADD 32b"],
                    [1, "u_mux/m0", 4.0, "mux.sv:18", "u_mux", None, None],
                ],
            )
            cand = _write_run(
                tmp / "cand",
                paths=[
                    [0, "setup", "r_a/CK", "r_out0/D", "CLK", -200.0],
                    [1, "setup", "r_b/CK", "r_out1/D", "CLK", -300.0],
                    [2, "setup", "r_d/CK", "r_new/D", "CLK", -100.0],
                ],
                points=[
                    [0, 0, 10, 0, "alu.sv:42"],
                    [1, 0, 11, 1, "mux.sv:18"],
                    [2, 0, 13, 2, "alu.sv:42"],
                ],
                cells=[
                    [0, "u_alu/add0", 15.0, "alu.sv:42", "u_alu", None, "ADD 32b"],
                    [1, "u_mux/m0", 4.0, "mux.sv:18", "u_mux", None, None],
                    [2, "u_alu/buf0", 1.5, "alu.sv:42", "u_alu", "setup repair", "ADD 32b"],
                ],
            )

            result = diff_tables.diff_runs(base, cand)
            s = result["summary"]
            self.assertAlmostEqual(s["base_wns_ns"], -0.45)
            self.assertAlmostEqual(s["cand_wns_ns"], -0.30)
            self.assertAlmostEqual(s["delta_wns_ns"], 0.15)
            self.assertAlmostEqual(s["base_tns_ns"], -0.65)
            self.assertAlmostEqual(s["cand_tns_ns"], -0.60)
            self.assertEqual(s["delta_cells"], 1)
            self.assertAlmostEqual(s["delta_area_um2"], 4.0)

            ep = result["endpoints"]
            self.assertEqual([r["endpoint"] for r in ep["regressed"]], ["r_out1/D"])
            self.assertEqual([r["endpoint"] for r in ep["improved"]], ["r_out0/D"])
            self.assertEqual([r["endpoint"] for r in ep["new"]], ["r_new/D"])
            self.assertEqual([r["endpoint"] for r in ep["resolved"]], ["r_gone/D"])

            by_origin = {r["key"]: r for r in result["by_rtl_origin"]}
            self.assertAlmostEqual(by_origin["alu.sv:42"]["delta_wns_ns"], 0.25)
            self.assertEqual(by_origin["alu.sv:42"]["delta_cells"], 1)
            self.assertAlmostEqual(by_origin["alu.sv:42"]["delta_area_um2"], 4.0)
            self.assertAlmostEqual(by_origin["mux.sv:18"]["delta_wns_ns"], -0.15)

            by_inst = {r["key"]: r for r in result["by_rtl_instance"]}
            self.assertEqual(by_inst["u_alu"]["delta_cells"], 1)
            self.assertAlmostEqual(by_inst["u_mux"]["delta_wns_ns"], -0.15)

    def test_improved_origin_not_buried_by_unchanged_cells(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            unchanged_cells = [
                [10 + i, f"u_idle_{i}", 2.0, f"idle.sv:{i + 1}", f"u_idle_{i}", None, None]
                for i in range(25)
            ]
            base = _write_run(
                tmp / "base",
                paths=[[0, "setup", "a/CK", "b/D", "CLK", -500.0]],
                points=[[0, 0, 1, 0, "alu.sv:10"]],
                cells=[[0, "u_alu/a0", 5.0, "alu.sv:10", "u_alu", None, None]] + unchanged_cells,
            )
            cand = _write_run(
                tmp / "cand",
                paths=[[0, "setup", "a/CK", "b/D", "CLK", -200.0]],
                points=[[0, 0, 1, 0, "alu.sv:10"]],
                cells=[[0, "u_alu/a0", 5.0, "alu.sv:10", "u_alu", None, None]] + unchanged_cells,
            )
            result = diff_tables.diff_runs(base, cand, top=5)
            keys = [r["key"] for r in result["by_rtl_origin"]]
            self.assertEqual(keys, ["alu.sv:10"])

    def test_mixed_tier_cells_on_one_side_does_not_report_false_area_loss(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            base = _write_run(
                tmp / "base",
                paths=[[0, "setup", "a/CK", "b/D", "CLK", -400.0]],
                points=[[0, 0, 1, 0, "alu.sv:5"]],
                cells=[[0, "u_alu/a0", 50.0, "alu.sv:5", "u_alu", None, None]],
            )
            cand = _write_run(
                tmp / "cand",
                paths=[[0, "setup", "a/CK", "b/D", "CLK", -300.0]],
                points=[[0, 0, 1, 0, "alu.sv:5"]],
                cells=None,
            )
            result = diff_tables.diff_runs(base, cand)
            self.assertIsNone(result["summary"]["delta_cells"])
            self.assertIsNone(result["summary"]["delta_area_um2"])
            row = result["by_rtl_origin"][0]
            self.assertEqual(row["key"], "alu.sv:5")
            self.assertEqual(row["base_cells"], 1)
            self.assertIsNone(row["cand_cells"])
            self.assertIsNone(row["delta_cells"])
            self.assertIsNone(row["delta_area_um2"])

    def test_default_check_setup_separates_hold_and_handles_nonfinite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            base = _write_run(
                tmp / "base",
                paths=[
                    [0, "setup", "a/CK", "b/D", "CLK", -500.0],
                    [1, "hold", "a/CK", "b/D", "CLK", -20.0],
                    [2, "setup", "c/CK", "d/D", "CLK", "inf"],
                ],
                points=[[0, 0, 1, 0, "pipe.sv:10"]],
                manifest_extra={"path_delay_type": "min_max"},
                write_schema=False,
            )
            cand = _write_run(
                tmp / "cand",
                paths=[
                    [0, "setup", "a/CK", "b/D", "CLK", -250.0],
                    [1, "hold", "a/CK", "b/D", "CLK", -80.0],
                    [2, "setup", "c/CK", "d/D", "CLK", "inf"],
                ],
                points=[[0, 0, 1, 0, "pipe.sv:10"]],
                manifest_extra={"path_delay_type": "min_max"},
                write_schema=False,
            )
            setup_res = diff_tables.diff_runs(base, cand)
            self.assertAlmostEqual(setup_res["summary"]["base_tns_ns"], -0.50)
            self.assertAlmostEqual(setup_res["summary"]["cand_tns_ns"], -0.25)
            self.assertEqual(setup_res["endpoints"]["counts"]["improved"], 1)
            self.assertEqual(setup_res["endpoints"]["counts"]["regressed"], 0)

            hold_res = diff_tables.diff_runs(base, cand, check_filter="hold")
            self.assertAlmostEqual(hold_res["summary"]["delta_wns_ns"], -0.06)
            self.assertEqual(hold_res["endpoints"]["counts"]["regressed"], 1)

            proc = subprocess.run(
                [sys.executable, str(SCRIPT), str(base), str(cand), "--json"],
                check=True,
                capture_output=True,
                text=True,
            )
            payload = json.loads(proc.stdout)
            self.assertAlmostEqual(payload["summary"]["delta_wns_ns"], 0.25)

    def test_cli_errors_and_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            empty = tmp / "empty"
            empty.mkdir()
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), str(empty), str(empty)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Missing paths.parquet", proc.stderr)

            bad_manifest = tmp / "bad_manifest"
            bad_manifest.mkdir()
            (bad_manifest / "manifest.json").write_text("{not json", encoding="utf-8")
            proc_m = subprocess.run(
                [sys.executable, str(SCRIPT), str(bad_manifest), str(bad_manifest)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_m.returncode, 2)
            self.assertIn("Cannot parse", proc_m.stderr)

            ok_dir = _write_run(
                tmp / "ok",
                paths=[[0, "setup", "a/CK", "b/D", "CLK", -100.0]],
                points=None,
            )
            proc_neg = subprocess.run(
                [sys.executable, str(SCRIPT), str(ok_dir), str(ok_dir), "--top", "-1"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc_neg.returncode, 0)

            zero_res = diff_tables.diff_runs(ok_dir, ok_dir, top=0)
            self.assertEqual(zero_res["by_rtl_origin"], [])
            self.assertEqual(zero_res["endpoints"]["regressed"], [])

    def test_missing_rtl_attribution_does_not_report_false_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Identical design: Tier-2 (with cells) vs Tier-1 (without cells)
            full = _write_run(
                tmp / "full",
                paths=[[0, "setup", "a/CK", "b/D", "CLK", -200.0]],
                points=[[0, 0, 10, 1, "alu.sv:42"]],
                cells=[[1, "u_alu/g0", 2.0, "alu.sv:42", "u_alu", "", ""]],
            )
            narrow = _write_run(
                tmp / "narrow",
                paths=[[0, "setup", "a/CK", "b/D", "CLK", -200.0]],
                points=[[0, 0, 10, 1, "alu.sv:42"]],
                cells=None,
            )
            mixed = diff_tables.diff_runs(full, narrow)
            # Identical slack and origin -> no false instance drop or cell delta
            self.assertEqual(mixed["by_rtl_origin"], [])
            self.assertEqual(mixed["by_rtl_instance"], [])
            self.assertIsNone(mixed["summary"]["delta_cells"])
            self.assertTrue(
                any("by_rtl_instance omitted" in n for n in mixed["summary"]["notes"])
            )

            # Full export with provenance vs full export without provenance:
            # design-wide cell/area totals still compare, but no fake provenance deltas.
            unattributed = _write_run(
                tmp / "unattributed",
                paths=[[0, "setup", "a/CK", "b/D", "CLK", -200.0]],
                points=[[0, 0, 10, 1, ""]],
                cells=[[1, "u_alu/g0", 2.5, "", "", "", ""]],
                manifest_extra={"provenance": False},
            )
            prov_vs_no = diff_tables.diff_runs(full, unattributed)
            self.assertEqual(prov_vs_no["summary"]["delta_cells"], 0)
            self.assertAlmostEqual(prov_vs_no["summary"]["delta_area_um2"], 0.5)
            self.assertEqual(prov_vs_no["by_rtl_origin"], [])
            self.assertEqual(prov_vs_no["by_rtl_instance"], [])

    def test_unexported_timing_checks_rejected_or_narrowed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            setup_only = _write_run(
                tmp / "setup_only",
                paths=[[0, "setup", "a/CK", "b/D", "CLK", -200.0]],
                points=None,
                manifest_extra={"path_delay_type": "max"},
            )
            hold_only = _write_run(
                tmp / "hold_only",
                paths=[[0, "hold", "a/CK", "b/D", "CLK", -50.0]],
                points=None,
                manifest_extra={"path_delay_type": "min"},
            )
            both_checks = _write_run(
                tmp / "both_checks",
                paths=[
                    [0, "setup", "a/CK", "b/D", "CLK", -150.0],
                    [1, "hold", "a/CK", "b/D", "CLK", -40.0],
                ],
                points=None,
                manifest_extra={"path_delay_type": "min_max"},
            )

            # --check hold against a setup-only baseline must fail cleanly (exit 2)
            with self.assertRaises(ValueError):
                diff_tables.diff_runs(setup_only, hold_only, check_filter="hold")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), str(setup_only), str(hold_only), "--check", "hold"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("path_delay_type='max'", proc.stderr)

            # --check all with disjoint setup-only vs hold-only must fail
            with self.assertRaises(ValueError):
                diff_tables.diff_runs(setup_only, hold_only, check_filter="all")

            # --check all with setup-only vs min_max narrows to shared setup check
            narrowed = diff_tables.diff_runs(setup_only, both_checks, check_filter="all")
            self.assertEqual(narrowed["summary"]["base_paths"], 1)
            self.assertEqual(narrowed["summary"]["cand_paths"], 1)
            self.assertEqual(narrowed["endpoints"]["counts"]["new"], 0)
            self.assertEqual(narrowed["endpoints"]["counts"]["improved"], 1)
            self.assertTrue(
                any("restricted --check all" in n for n in narrowed["summary"]["notes"])
            )


if __name__ == "__main__":
    unittest.main()
