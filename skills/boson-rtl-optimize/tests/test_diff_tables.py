import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest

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
    points: list[list[object]],
    cells: list[list[object]] | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(
        json.dumps({"design": design, "timing": "current", "provenance": True}),
        encoding="utf-8",
    )
    schema_rows = [
        ["paths", "path_id", "uint32", "", ""],
        ["paths", "check", "string", "", ""],
        ["paths", "startpoint", "string", "", ""],
        ["paths", "endpoint", "string", "", ""],
        ["paths", "path_group", "string", "", ""],
        ["paths", "slack_ps", "float32", "ps", ""],
        ["path_points", "path_id", "uint32", "", ""],
        ["path_points", "seq", "uint32", "", ""],
        ["path_points", "pin_id", "uint32", "", ""],
        ["path_points", "cell_id", "uint32", "", ""],
        ["path_points", "rtl_origin", "string", "", ""],
    ]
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
    _write_csv(root / "schema.csv", ["table", "column", "type", "unit", "description"], schema_rows)
    _write_csv(
        root / "paths.csv",
        ["path_id", "check", "startpoint", "endpoint", "path_group", "slack_ps"],
        paths,
    )
    _write_csv(
        root / "path_points.csv",
        ["path_id", "seq", "pin_id", "cell_id", "rtl_origin"],
        points,
    )
    if cells is not None:
        _write_csv(
            root / "cells.csv",
            ["cell_id", "name", "area_um2", "rtl_origin", "rtl_instance", "inserted_by", "datapath_block"],
            cells,
        )
    return root


def test_diff_tables_reports_wns_tns_endpoints_and_provenance(tmp_path: Path) -> None:
    base = _write_run(
        tmp_path / "base",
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
        tmp_path / "cand",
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
    assert s["base_wns_ns"] == pytest.approx(-0.45)
    assert s["cand_wns_ns"] == pytest.approx(-0.30)
    assert s["delta_wns_ns"] == pytest.approx(0.15)
    assert s["base_tns_ns"] == pytest.approx(-0.65)
    assert s["cand_tns_ns"] == pytest.approx(-0.60)
    assert s["delta_cells"] == 1
    assert s["delta_area_um2"] == pytest.approx(4.0)

    ep = result["endpoints"]
    assert [r["endpoint"] for r in ep["regressed"]] == ["r_out1/D"]
    assert [r["endpoint"] for r in ep["improved"]] == ["r_out0/D"]
    assert [r["endpoint"] for r in ep["new"]] == ["r_new/D"]
    assert [r["endpoint"] for r in ep["resolved"]] == ["r_gone/D"]

    by_origin = {r["key"]: r for r in result["by_rtl_origin"]}
    assert by_origin["alu.sv:42"]["delta_wns_ns"] == pytest.approx(0.25)
    assert by_origin["alu.sv:42"]["delta_cells"] == 1
    assert by_origin["alu.sv:42"]["delta_area_um2"] == pytest.approx(4.0)
    assert by_origin["mux.sv:18"]["delta_wns_ns"] == pytest.approx(-0.15)

    by_inst = {r["key"]: r for r in result["by_rtl_instance"]}
    assert by_inst["u_alu"]["delta_cells"] == 1
    assert by_inst["u_mux"]["delta_wns_ns"] == pytest.approx(-0.15)


def test_diff_tables_works_without_cells_table_and_cli_json(tmp_path: Path) -> None:
    base = _write_run(
        tmp_path / "b",
        paths=[[0, "setup", "a/CK", "b/D", "CLK", -500.0]],
        points=[[0, 0, 1, 0, "pipe.sv:10"]],
        cells=None,
    )
    cand = _write_run(
        tmp_path / "c",
        paths=[[0, "setup", "a/CK", "b/D", "CLK", -250.0]],
        points=[[0, 0, 1, 0, "pipe.sv:10"]],
        cells=None,
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(base), str(cand), "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["summary"]["delta_wns_ns"] == pytest.approx(0.25)
    assert payload["summary"]["delta_cells"] is None
    assert payload["by_rtl_origin"][0]["key"] == "pipe.sv:10"

    text_proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(base), str(cand)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "pipe.sv:10" in text_proc.stdout
    assert "WNS (ns)" in text_proc.stdout


def test_diff_tables_missing_paths_exits_nonzero(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(empty), str(empty)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2
    assert "Missing paths.parquet" in proc.stderr
