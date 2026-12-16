#!/usr/bin/env python3
"""Compare two boson write_design_tables directories by timing and RTL provenance.

Reads Parquet tables when pyarrow or duckdb is installed, and CSV tables with
standard-library Python alone.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


def _load_parquet_rows(path: Path) -> list[dict[str, Any]]:
    try:
        import pyarrow.parquet as pq  # type: ignore[import-not-found]

        return pq.read_table(path).to_pylist()
    except ImportError:
        pass
    try:
        import duckdb  # type: ignore[import-not-found]

        rel = duckdb.read_parquet(str(path))
        cols = rel.columns
        return [dict(zip(cols, row)) for row in rel.fetchall()]
    except ImportError as exc:
        raise RuntimeError(
            f"Cannot read Parquet file '{path}': neither 'pyarrow' nor 'duckdb' is installed. "
            "Install one (`pip install pyarrow` or `pip install duckdb`) or export with "
            "`write_design_tables ... -format csv`."
        ) from exc


def _parse_csv_value(raw: str, col_type: str | None) -> Any:
    if raw == "":
        return None
    if col_type in ("uint32", "int32"):
        try:
            return int(raw)
        except ValueError:
            return raw
    if col_type in ("float32", "float64"):
        try:
            val = float(raw)
            return None if math.isnan(val) else val
        except ValueError:
            return raw
    if col_type == "bool":
        return raw.lower() == "true"
    return raw


def _load_csv_schema(directory: Path) -> dict[tuple[str, str], str]:
    schema_path = directory / "schema.csv"
    if not schema_path.exists():
        return {}
    types: dict[tuple[str, str], str] = {}
    with schema_path.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            t = row.get("table")
            c = row.get("column")
            ty = row.get("type")
            if t and c and ty:
                types[(t, c)] = ty
    return types


def _load_table(directory: Path, name: str, csv_schema: dict[tuple[str, str], str]) -> list[dict[str, Any]] | None:
    pq_path = directory / f"{name}.parquet"
    if pq_path.exists():
        return _load_parquet_rows(pq_path)
    csv_path = directory / f"{name}.csv"
    if csv_path.exists():
        rows: list[dict[str, Any]] = []
        with csv_path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for raw_row in reader:
                rows.append(
                    {
                        col: _parse_csv_value(val, csv_schema.get((name, col)))
                        for col, val in raw_row.items()
                    }
                )
        return rows
    return None


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s if s else None


def _load_run(directory: Path, check_filter: str) -> dict[str, Any]:
    if not directory.is_dir():
        raise FileNotFoundError(f"Directory does not exist: {directory}")
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    csv_schema = _load_csv_schema(directory)

    paths_rows = _load_table(directory, "paths", csv_schema)
    if paths_rows is None:
        raise FileNotFoundError(
            f"Missing paths.parquet / paths.csv in '{directory}'. "
            "Include 'paths' in write_design_tables -tables."
        )
    points_rows = _load_table(directory, "path_points", csv_schema)
    cells_rows = _load_table(directory, "cells", csv_schema)

    filtered_paths: list[dict[str, Any]] = []
    endpoints: dict[tuple[str, str], dict[str, Any]] = {}
    path_by_id: dict[int, dict[str, Any]] = {}

    for row in paths_rows:
        check = _as_str(row.get("check")) or "setup"
        if check_filter != "all" and check != check_filter:
            continue
        slack_ps = _as_float(row.get("slack_ps"))
        endpoint = _as_str(row.get("endpoint")) or "<unknown>"
        pid = _as_int(row.get("path_id"))
        entry = {
            "path_id": pid,
            "check": check,
            "endpoint": endpoint,
            "startpoint": _as_str(row.get("startpoint")),
            "path_group": _as_str(row.get("path_group")),
            "slack_ps": slack_ps,
            "slack_ns": slack_ps / 1000.0 if slack_ps is not None else None,
        }
        filtered_paths.append(entry)
        if pid is not None:
            path_by_id[pid] = entry
        key = (check, endpoint)
        prev = endpoints.get(key)
        if prev is None or (
            slack_ps is not None and (prev["slack_ps"] is None or slack_ps < prev["slack_ps"])
        ):
            endpoints[key] = entry

    slacks_ps = [p["slack_ps"] for p in filtered_paths if p["slack_ps"] is not None]
    violating = [s for s in slacks_ps if s < 0.0]
    wns_ns = min(slacks_ps) / 1000.0 if slacks_ps else None
    tns_ns = sum(violating) / 1000.0 if slacks_ps else None

    cell_by_id: dict[int, dict[str, Any]] = {}
    cell_count: int | None = None
    total_area_um2: float | None = None
    cell_origin_stats: dict[str, dict[str, Any]] = defaultdict(lambda: {"cells": 0, "area_um2": 0.0})
    cell_inst_stats: dict[str, dict[str, Any]] = defaultdict(lambda: {"cells": 0, "area_um2": 0.0})
    if cells_rows is not None:
        cell_count = len(cells_rows)
        area_sum = 0.0
        for row in cells_rows:
            cid = _as_int(row.get("cell_id"))
            area = _as_float(row.get("area_um2")) or 0.0
            area_sum += area
            origin = _as_str(row.get("rtl_origin"))
            inst = _as_str(row.get("rtl_instance"))
            if cid is not None:
                cell_by_id[cid] = {
                    "rtl_origin": origin,
                    "rtl_instance": inst,
                    "inserted_by": _as_str(row.get("inserted_by")),
                    "datapath_block": _as_str(row.get("datapath_block")),
                    "area_um2": area,
                }
            if origin:
                cell_origin_stats[origin]["cells"] += 1
                cell_origin_stats[origin]["area_um2"] += area
            if inst:
                cell_inst_stats[inst]["cells"] += 1
                cell_inst_stats[inst]["area_um2"] += area
        total_area_um2 = area_sum

    origin_paths: dict[str, set[int]] = defaultdict(set)
    inst_paths: dict[str, set[int]] = defaultdict(set)
    if points_rows is not None:
        for row in points_rows:
            pid = _as_int(row.get("path_id"))
            if pid is None or pid not in path_by_id:
                continue
            origin = _as_str(row.get("rtl_origin"))
            cid = _as_int(row.get("cell_id"))
            inst = None
            if cid is not None and cid in cell_by_id:
                cell_meta = cell_by_id[cid]
                if origin is None:
                    origin = cell_meta["rtl_origin"]
                inst = cell_meta["rtl_instance"]
            if origin:
                origin_paths[origin].add(pid)
            if inst:
                inst_paths[inst].add(pid)

    def _summarize_group_paths(group_map: dict[str, set[int]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for key, pids in group_map.items():
            group_slacks = [
                path_by_id[pid]["slack_ps"]
                for pid in pids
                if path_by_id[pid]["slack_ps"] is not None
            ]
            out[key] = {
                "paths": len(pids),
                "violating_paths": sum(1 for s in group_slacks if s < 0.0),
                "wns_ns": min(group_slacks) / 1000.0 if group_slacks else None,
            }
        return out

    return {
        "dir": str(directory),
        "design": manifest.get("design"),
        "timing": manifest.get("timing"),
        "provenance": manifest.get("provenance"),
        "path_count": len(filtered_paths),
        "violating_paths": len(violating),
        "wns_ns": wns_ns,
        "tns_ns": tns_ns,
        "cell_count": cell_count,
        "total_area_um2": total_area_um2,
        "endpoints": endpoints,
        "origin_paths": _summarize_group_paths(origin_paths),
        "inst_paths": _summarize_group_paths(inst_paths),
        "cell_origin_stats": dict(cell_origin_stats),
        "cell_inst_stats": dict(cell_inst_stats),
    }


def _opt_delta(cand: float | None, base: float | None) -> float | None:
    if cand is None or base is None:
        return None
    return cand - base


def _merge_provenance(
    base_paths: dict[str, dict[str, Any]],
    cand_paths: dict[str, dict[str, Any]],
    base_cells: dict[str, dict[str, Any]],
    cand_cells: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    keys = set(base_paths) | set(cand_paths) | set(base_cells) | set(cand_cells)
    rows: list[dict[str, Any]] = []
    for key in keys:
        bp = base_paths.get(key)
        cp = cand_paths.get(key)
        bc = base_cells.get(key)
        cc = cand_cells.get(key)
        base_wns = bp["wns_ns"] if bp else None
        cand_wns = cp["wns_ns"] if cp else None
        delta_wns = _opt_delta(cand_wns, base_wns)
        base_v = bp["violating_paths"] if bp else 0
        cand_v = cp["violating_paths"] if cp else 0
        base_c = bc["cells"] if bc else None
        cand_c = cc["cells"] if cc else None
        base_a = bc["area_um2"] if bc else None
        cand_a = cc["area_um2"] if cc else None
        delta_area = (
            (cand_a or 0.0) - (base_a or 0.0)
            if (base_a is not None or cand_a is not None)
            else None
        )
        delta_cells = (
            (cand_c or 0) - (base_c or 0)
            if (base_c is not None or cand_c is not None)
            else None
        )
        rows.append(
            {
                "key": key,
                "base_wns_ns": base_wns,
                "cand_wns_ns": cand_wns,
                "delta_wns_ns": delta_wns,
                "base_violating_paths": base_v,
                "cand_violating_paths": cand_v,
                "delta_violating_paths": cand_v - base_v,
                "base_cells": base_c,
                "cand_cells": cand_c,
                "delta_cells": delta_cells,
                "delta_area_um2": delta_area,
            }
        )
    rows.sort(
        key=lambda r: (
            r["delta_wns_ns"] if r["delta_wns_ns"] is not None else 0.0,
            -(abs(r["delta_violating_paths"])),
            -(abs(r["delta_area_um2"]) if r["delta_area_um2"] is not None else 0.0),
            r["key"],
        )
    )
    return rows


def diff_runs(base_dir: Path, cand_dir: Path, check_filter: str = "all", top: int = 15) -> dict[str, Any]:
    base = _load_run(base_dir, check_filter)
    cand = _load_run(cand_dir, check_filter)

    summary = {
        "check_filter": check_filter,
        "base_dir": base["dir"],
        "cand_dir": cand["dir"],
        "design": cand["design"] or base["design"],
        "base_wns_ns": base["wns_ns"],
        "cand_wns_ns": cand["wns_ns"],
        "delta_wns_ns": _opt_delta(cand["wns_ns"], base["wns_ns"]),
        "base_tns_ns": base["tns_ns"],
        "cand_tns_ns": cand["tns_ns"],
        "delta_tns_ns": _opt_delta(cand["tns_ns"], base["tns_ns"]),
        "base_violating_paths": base["violating_paths"],
        "cand_violating_paths": cand["violating_paths"],
        "delta_violating_paths": cand["violating_paths"] - base["violating_paths"],
        "base_paths": base["path_count"],
        "cand_paths": cand["path_count"],
        "base_cells": base["cell_count"],
        "cand_cells": cand["cell_count"],
        "delta_cells": (
            cand["cell_count"] - base["cell_count"]
            if base["cell_count"] is not None and cand["cell_count"] is not None
            else None
        ),
        "base_area_um2": base["total_area_um2"],
        "cand_area_um2": cand["total_area_um2"],
        "delta_area_um2": _opt_delta(cand["total_area_um2"], base["total_area_um2"]),
    }

    all_ep_keys = set(base["endpoints"]) | set(cand["endpoints"])
    regressed: list[dict[str, Any]] = []
    improved: list[dict[str, Any]] = []
    new_endpoints: list[dict[str, Any]] = []
    resolved_endpoints: list[dict[str, Any]] = []

    for key in all_ep_keys:
        check, endpoint = key
        b = base["endpoints"].get(key)
        c = cand["endpoints"].get(key)
        if b is not None and c is not None:
            delta = _opt_delta(c["slack_ns"], b["slack_ns"])
            if delta is None or abs(delta) < 1e-6:
                continue
            row = {
                "check": check,
                "endpoint": endpoint,
                "base_slack_ns": b["slack_ns"],
                "cand_slack_ns": c["slack_ns"],
                "delta_ns": delta,
            }
            if delta < 0.0:
                regressed.append(row)
            else:
                improved.append(row)
        elif c is not None:
            new_endpoints.append(
                {
                    "check": check,
                    "endpoint": endpoint,
                    "cand_slack_ns": c["slack_ns"],
                }
            )
        elif b is not None:
            resolved_endpoints.append(
                {
                    "check": check,
                    "endpoint": endpoint,
                    "base_slack_ns": b["slack_ns"],
                }
            )

    regressed.sort(key=lambda r: (r["delta_ns"], r["endpoint"]))
    improved.sort(key=lambda r: (-r["delta_ns"], r["endpoint"]))
    new_endpoints.sort(
        key=lambda r: (
            r["cand_slack_ns"] if r["cand_slack_ns"] is not None else float("inf"),
            r["endpoint"],
        )
    )
    resolved_endpoints.sort(
        key=lambda r: (
            r["base_slack_ns"] if r["base_slack_ns"] is not None else float("inf"),
            r["endpoint"],
        )
    )

    by_rtl_origin = _merge_provenance(
        base["origin_paths"],
        cand["origin_paths"],
        base["cell_origin_stats"],
        cand["cell_origin_stats"],
    )
    by_rtl_instance = _merge_provenance(
        base["inst_paths"],
        cand["inst_paths"],
        base["cell_inst_stats"],
        cand["cell_inst_stats"],
    )

    return {
        "summary": summary,
        "endpoints": {
            "regressed": regressed[:top],
            "improved": improved[:top],
            "new": new_endpoints[:top],
            "resolved": resolved_endpoints[:top],
            "counts": {
                "regressed": len(regressed),
                "improved": len(improved),
                "new": len(new_endpoints),
                "resolved": len(resolved_endpoints),
            },
        },
        "by_rtl_origin": by_rtl_origin[:top],
        "by_rtl_instance": by_rtl_instance[:top],
    }


def _fmt_num(v: float | None, signed: bool = False, digits: int = 3) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.{digits}f}" if signed else f"{v:.{digits}f}"


def format_report(diff: dict[str, Any]) -> str:
    s = diff["summary"]
    lines = [
        f"Design table diff ({s['design'] or 'unknown'}, check={s['check_filter']})",
        f"  base: {s['base_dir']}",
        f"  cand: {s['cand_dir']}",
        "",
        "Summary:",
        f"  WNS (ns)        : {_fmt_num(s['base_wns_ns'])} -> {_fmt_num(s['cand_wns_ns'])} ({_fmt_num(s['delta_wns_ns'], signed=True)})",
        f"  TNS (ns)        : {_fmt_num(s['base_tns_ns'])} -> {_fmt_num(s['cand_tns_ns'])} ({_fmt_num(s['delta_tns_ns'], signed=True)})",
        f"  Violating paths : {s['base_violating_paths']} -> {s['cand_violating_paths']} ({s['delta_violating_paths']:+d})  [exported: {s['base_paths']} -> {s['cand_paths']}]",
    ]
    if s["base_cells"] is not None or s["cand_cells"] is not None:
        dc = f"{s['delta_cells']:+d}" if s["delta_cells"] is not None else "n/a"
        lines.append(
            f"  Cells           : {s['base_cells']} -> {s['cand_cells']} ({dc})"
        )
        lines.append(
            f"  Area (um2)      : {_fmt_num(s['base_area_um2'], digits=2)} -> {_fmt_num(s['cand_area_um2'], digits=2)} ({_fmt_num(s['delta_area_um2'], signed=True, digits=2)})"
        )

    ep = diff["endpoints"]
    counts = ep["counts"]
    lines.append("")
    lines.append(
        f"Endpoints: {counts['regressed']} regressed, {counts['improved']} improved, "
        f"{counts['new']} new, {counts['resolved']} resolved"
    )
    if ep["regressed"]:
        lines.append("  Worst regressed:")
        for r in ep["regressed"]:
            lines.append(
                f"    [{r['check']}] {r['endpoint']}: "
                f"{_fmt_num(r['base_slack_ns'])} -> {_fmt_num(r['cand_slack_ns'])} "
                f"({_fmt_num(r['delta_ns'], signed=True)} ns)"
            )
    if ep["improved"]:
        lines.append("  Top improved:")
        for r in ep["improved"]:
            lines.append(
                f"    [{r['check']}] {r['endpoint']}: "
                f"{_fmt_num(r['base_slack_ns'])} -> {_fmt_num(r['cand_slack_ns'])} "
                f"({_fmt_num(r['delta_ns'], signed=True)} ns)"
            )
    if ep["new"]:
        lines.append("  New endpoints in exported paths:")
        for r in ep["new"]:
            lines.append(
                f"    [{r['check']}] {r['endpoint']}: {_fmt_num(r['cand_slack_ns'])} ns"
            )
    if ep["resolved"]:
        lines.append("  Resolved/dropped endpoints:")
        for r in ep["resolved"]:
            lines.append(
                f"    [{r['check']}] {r['endpoint']}: was {_fmt_num(r['base_slack_ns'])} ns"
            )

    for title, rows in [
        ("By RTL origin (file:line)", diff["by_rtl_origin"]),
        ("By RTL instance", diff["by_rtl_instance"]),
    ]:
        if not rows:
            continue
        lines.append("")
        lines.append(f"{title}:")
        for r in rows:
            parts = [
                f"wns {_fmt_num(r['base_wns_ns'])}->{_fmt_num(r['cand_wns_ns'])} ({_fmt_num(r['delta_wns_ns'], signed=True)} ns)",
                f"viol {r['base_violating_paths']}->{r['cand_violating_paths']} ({r['delta_violating_paths']:+d})",
            ]
            if r["delta_cells"] is not None:
                parts.append(f"cells {r['delta_cells']:+d}")
            if r["delta_area_um2"] is not None:
                parts.append(f"area {_fmt_num(r['delta_area_um2'], signed=True, digits=2)} um2")
            lines.append(f"  {r['key']}: " + ", ".join(parts))

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Compare two boson write_design_tables directories (Parquet or CSV) by "
            "WNS/TNS shift, changed endpoints, and RTL provenance (rtl_origin / rtl_instance)."
        )
    )
    parser.add_argument("base_dir", type=Path, help="Baseline write_design_tables directory")
    parser.add_argument("cand_dir", type=Path, help="Candidate write_design_tables directory")
    parser.add_argument(
        "--check",
        choices=("setup", "hold", "all"),
        default="all",
        help="Filter paths by timing check type (default: all)",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=15,
        help="Maximum rows per section (default: 15)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON instead of a text report",
    )
    args = parser.parse_args(argv)
    try:
        result = diff_runs(args.base_dir, args.cand_dir, check_filter=args.check, top=args.top)
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(format_report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
