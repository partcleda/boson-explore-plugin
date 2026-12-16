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

PATHS_COLS = ("path_id", "check", "endpoint", "slack_ps")
POINTS_COLS = ("path_id", "cell_id", "rtl_origin")
CELLS_COLS = ("cell_id", "area_um2", "rtl_origin", "rtl_instance")


def _load_parquet_rows(path: Path, columns: tuple[str, ...]) -> list[dict[str, Any]]:
    try:
        import pyarrow.parquet as pq  # type: ignore[import-not-found]

        try:
            avail = set(pq.read_schema(path).names)
            selected = [c for c in columns if c in avail]
            return pq.read_table(path, columns=selected).to_pylist()
        except Exception as exc:
            raise RuntimeError(f"Cannot read Parquet file '{path}': {exc}") from exc
    except ImportError:
        pass
    try:
        import duckdb  # type: ignore[import-not-found]

        try:
            rel = duckdb.read_parquet(str(path))
            avail = set(rel.columns)
            selected = [c for c in columns if c in avail]
            if not selected:
                return [{} for _ in range(rel.count("*").fetchone()[0])]
            proj = rel.project(", ".join(f'"{c}"' for c in selected))
            return [dict(zip(selected, row)) for row in proj.fetchall()]
        except Exception as exc:
            raise RuntimeError(f"Cannot read Parquet file '{path}': {exc}") from exc
    except ImportError as exc:
        raise RuntimeError(
            f"Cannot read Parquet file '{path}': neither 'pyarrow' nor 'duckdb' is installed. "
            "Install one (`pip install pyarrow` or `pip install duckdb`) or export with "
            "`write_design_tables ... -format csv`."
        ) from exc


def _parse_csv_value(raw: str | None, col_type: str | None) -> Any:
    if raw is None or raw == "":
        return None
    if col_type in ("uint32", "int32"):
        try:
            return int(raw)
        except ValueError:
            return raw
    if col_type in ("float32", "float64"):
        try:
            val = float(raw)
            return val if math.isfinite(val) else None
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
    try:
        with schema_path.open("r", encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                t = row.get("table")
                c = row.get("column")
                ty = row.get("type")
                if t and c and ty:
                    types[(t, c)] = ty
    except (OSError, csv.Error) as exc:
        raise RuntimeError(f"Cannot read schema file '{schema_path}': {exc}") from exc
    return types


def _load_csv_rows(
    path: Path,
    name: str,
    columns: tuple[str, ...],
    csv_schema: dict[tuple[str, str], str],
) -> list[dict[str, Any]]:
    wanted = set(columns)
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for raw_row in reader:
                rows.append(
                    {
                        col: _parse_csv_value(val, csv_schema.get((name, col)))
                        for col, val in raw_row.items()
                        if col in wanted
                    }
                )
    except (OSError, csv.Error) as exc:
        raise RuntimeError(f"Cannot read CSV file '{path}': {exc}") from exc
    return rows


def _load_table(
    directory: Path,
    name: str,
    columns: tuple[str, ...],
    preferred_format: str | None,
    csv_schema: dict[tuple[str, str], str],
) -> list[dict[str, Any]] | None:
    pq_path = directory / f"{name}.parquet"
    csv_path = directory / f"{name}.csv"
    order = ("csv", "parquet") if preferred_format == "csv" else ("parquet", "csv")
    for fmt in order:
        if fmt == "parquet" and pq_path.exists():
            return _load_parquet_rows(pq_path, columns)
        if fmt == "csv" and csv_path.exists():
            return _load_csv_rows(csv_path, name, columns, csv_schema)
    return None


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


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


def _load_manifest(directory: Path) -> dict[str, Any]:
    manifest_path = directory / "manifest.json"
    if not manifest_path.exists():
        return {}
    try:
        parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot parse '{manifest_path}': {exc}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(f"Manifest '{manifest_path}' must be a JSON object.")
    return parsed


def _covered_checks(path_delay_type: str | None) -> set[str] | None:
    if path_delay_type == "max":
        return {"setup"}
    if path_delay_type == "min":
        return {"hold"}
    if path_delay_type == "min_max":
        return {"setup", "hold"}
    return None


def _resolve_checks(
    check_filter: str,
    base_delay_type: str | None,
    cand_delay_type: str | None,
    notes: list[str],
) -> set[str]:
    base_cov = _covered_checks(base_delay_type)
    cand_cov = _covered_checks(cand_delay_type)
    if check_filter != "all":
        if base_cov is not None and check_filter not in base_cov:
            raise ValueError(
                f"Cannot compare --check {check_filter}: base export has "
                f"path_delay_type={base_delay_type!r} (covers {', '.join(sorted(base_cov))})."
            )
        if cand_cov is not None and check_filter not in cand_cov:
            raise ValueError(
                f"Cannot compare --check {check_filter}: cand export has "
                f"path_delay_type={cand_delay_type!r} (covers {', '.join(sorted(cand_cov))})."
            )
        return {check_filter}

    requested = {"setup", "hold"}
    shared = set(requested)
    if base_cov is not None:
        shared &= base_cov
    if cand_cov is not None:
        shared &= cand_cov
    if not shared:
        raise ValueError(
            f"Cannot compare --check all: base (path_delay_type={base_delay_type!r}) and "
            f"cand (path_delay_type={cand_delay_type!r}) share no exported timing checks."
        )
    if shared != requested:
        skipped = ", ".join(sorted(requested - shared))
        kept = ", ".join(sorted(shared))
        notes.append(
            f"restricted --check all to shared exported check(s) ({kept}); "
            f"skipped {skipped} (base path_delay_type={base_delay_type!r}, cand path_delay_type={cand_delay_type!r})"
        )
    return shared


def _load_run(
    directory: Path,
    allowed_checks: set[str],
    manifest: dict[str, Any],
) -> dict[str, Any]:
    preferred_fmt = _as_str(manifest.get("format"))
    csv_schema = _load_csv_schema(directory)

    paths_rows = _load_table(directory, "paths", PATHS_COLS, preferred_fmt, csv_schema)
    if paths_rows is None:
        raise FileNotFoundError(
            f"Missing paths.parquet / paths.csv in '{directory}'. "
            "Include 'paths' in write_design_tables -tables."
        )
    points_rows = _load_table(directory, "path_points", POINTS_COLS, preferred_fmt, csv_schema)
    cells_rows = _load_table(directory, "cells", CELLS_COLS, preferred_fmt, csv_schema)

    filtered_path_count = 0
    endpoints: dict[tuple[str, str], dict[str, Any]] = {}
    path_by_id: dict[int, dict[str, Any]] = {}

    for row in paths_rows:
        check = _as_str(row.get("check")) or "setup"
        if check not in allowed_checks:
            continue
        filtered_path_count += 1
        slack_ps = _as_float(row.get("slack_ps"))
        endpoint = _as_str(row.get("endpoint")) or "<unknown>"
        pid = _as_int(row.get("path_id"))
        entry = {
            "path_id": pid,
            "check": check,
            "endpoint": endpoint,
            "slack_ps": slack_ps,
            "slack_ns": slack_ps / 1000.0 if slack_ps is not None else None,
        }
        if pid is not None:
            path_by_id[pid] = entry
        key = (check, endpoint)
        prev = endpoints.get(key)
        if prev is None or (
            slack_ps is not None and (prev["slack_ps"] is None or slack_ps < prev["slack_ps"])
        ):
            endpoints[key] = entry

    slacks_ps = [ep["slack_ps"] for ep in endpoints.values() if ep["slack_ps"] is not None]
    violating = [s for s in slacks_ps if s < 0.0]
    wns_ns = min(slacks_ps) / 1000.0 if slacks_ps else None
    tns_ns = sum(violating) / 1000.0 if slacks_ps else None

    cell_by_id: dict[int, tuple[str | None, str | None]] = {}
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
            if cid is not None and (origin is not None or inst is not None):
                cell_by_id[cid] = (origin, inst)
            if origin:
                cell_origin_stats[origin]["cells"] += 1
                cell_origin_stats[origin]["area_um2"] += area
            if inst:
                cell_inst_stats[inst]["cells"] += 1
                cell_inst_stats[inst]["area_um2"] += area
        total_area_um2 = area_sum

    origin_paths: dict[str, set[int]] = defaultdict(set)
    inst_paths: dict[str, set[int]] = defaultdict(set)
    filtered_points_count = 0
    if points_rows is not None:
        for row in points_rows:
            pid = _as_int(row.get("path_id"))
            if pid is None or pid not in path_by_id:
                continue
            filtered_points_count += 1
            origin = _as_str(row.get("rtl_origin"))
            cid = _as_int(row.get("cell_id"))
            inst = None
            if cid is not None and cid in cell_by_id:
                cell_origin, cell_inst = cell_by_id[cid]
                if origin is None:
                    origin = cell_origin
                inst = cell_inst
            if origin:
                origin_paths[origin].add(pid)
            if inst:
                inst_paths[inst].add(pid)

    prov_flag = manifest.get("provenance")
    has_points = points_rows is not None
    has_cells = cells_rows is not None
    has_origin_timing = has_points and (
        prov_flag is True
        or (prov_flag is not False and (bool(origin_paths) or filtered_points_count == 0))
    )
    has_instance_timing = has_points and has_cells and (
        prov_flag is True
        or (prov_flag is not False and (bool(inst_paths) or filtered_points_count == 0))
    )
    has_cell_origin = has_cells and (
        prov_flag is True
        or (prov_flag is not False and (bool(cell_origin_stats) or cell_count == 0))
    )
    has_cell_inst = has_cells and (
        prov_flag is True
        or (prov_flag is not False and (bool(cell_inst_stats) or cell_count == 0))
    )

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
        "design": _as_str(manifest.get("design")),
        "timing": _as_str(manifest.get("timing")),
        "provenance": prov_flag,
        "path_max_paths": _as_int(manifest.get("path_max_paths")),
        "path_delay_type": _as_str(manifest.get("path_delay_type")),
        "path_count": filtered_path_count,
        "endpoint_count": len(endpoints),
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
        "has_origin_timing": has_origin_timing,
        "has_instance_timing": has_instance_timing,
        "has_cell_origin": has_cell_origin,
        "has_cell_inst": has_cell_inst,
    }


def _opt_delta(cand: float | None, base: float | None) -> float | None:
    if cand is None or base is None:
        return None
    d = cand - base
    return d if math.isfinite(d) else None


def _provenance_sort_key(row: dict[str, Any]) -> tuple[Any, ...]:
    dw = row["delta_wns_ns"]
    dv = row["delta_violating_paths"]
    abs_dv = abs(dv) if dv is not None else 0
    da = abs(row["delta_area_um2"]) if row["delta_area_um2"] is not None else 0.0
    dc = abs(row["delta_cells"]) if row["delta_cells"] is not None else 0
    if dw is not None and abs(dw) >= 1e-6:
        bucket = 0 if dw < 0.0 else 1
        return (bucket, -abs(dw), -abs_dv, -da, -dc, row["key"])
    if abs_dv != 0:
        return (2, 0.0, -abs_dv, -da, -dc, row["key"])
    return (3, 0.0, 0, -da, -dc, row["key"])


def _merge_provenance(
    base_paths: dict[str, dict[str, Any]],
    cand_paths: dict[str, dict[str, Any]],
    base_cells: dict[str, dict[str, Any]],
    cand_cells: dict[str, dict[str, Any]],
    compare_timing: bool,
    base_has_cells: bool,
    cand_has_cells: bool,
) -> list[dict[str, Any]]:
    compare_cells = base_has_cells and cand_has_cells
    if not compare_timing and not compare_cells:
        return []
    keys: set[str] = set()
    if compare_timing:
        keys |= set(base_paths) | set(cand_paths)
    if compare_cells:
        keys |= set(base_cells) | set(cand_cells)

    rows: list[dict[str, Any]] = []
    for key in keys:
        bp = base_paths.get(key) if compare_timing else None
        cp = cand_paths.get(key) if compare_timing else None
        bc = base_cells.get(key) if base_has_cells else None
        cc = cand_cells.get(key) if cand_has_cells else None

        if compare_timing:
            base_wns = bp["wns_ns"] if bp else None
            cand_wns = cp["wns_ns"] if cp else None
            delta_wns = _opt_delta(cand_wns, base_wns)
            base_v: int | None = bp["violating_paths"] if bp else 0
            cand_v: int | None = cp["violating_paths"] if cp else 0
            delta_v: int | None = cand_v - base_v
            wns_changed = (delta_wns is not None and abs(delta_wns) >= 1e-6) or (
                (base_wns is None) != (cand_wns is None)
            )
            viol_changed = delta_v != 0
        else:
            base_wns = None
            cand_wns = None
            delta_wns = None
            base_v = None
            cand_v = None
            delta_v = None
            wns_changed = False
            viol_changed = False

        base_c: int | None = (bc["cells"] if bc else 0) if base_has_cells else None
        cand_c: int | None = (cc["cells"] if cc else 0) if cand_has_cells else None
        if compare_cells:
            assert base_c is not None and cand_c is not None
            base_a = bc["area_um2"] if bc else 0.0
            cand_a = cc["area_um2"] if cc else 0.0
            delta_cells: int | None = cand_c - base_c
            delta_area: float | None = cand_a - base_a
            cells_changed = bool(delta_cells) or (
                delta_area is not None and abs(delta_area) >= 1e-6
            )
        else:
            delta_cells = None
            delta_area = None
            cells_changed = False

        if not wns_changed and not viol_changed and not cells_changed:
            continue

        rows.append(
            {
                "key": key,
                "base_wns_ns": base_wns,
                "cand_wns_ns": cand_wns,
                "delta_wns_ns": delta_wns,
                "base_violating_paths": base_v,
                "cand_violating_paths": cand_v,
                "delta_violating_paths": delta_v,
                "base_cells": base_c,
                "cand_cells": cand_c,
                "delta_cells": delta_cells,
                "delta_area_um2": delta_area,
            }
        )
    rows.sort(key=_provenance_sort_key)
    return rows


def diff_runs(base_dir: Path, cand_dir: Path, check_filter: str = "setup", top: int = 15) -> dict[str, Any]:
    if top < 0:
        raise ValueError(f"--top must be non-negative (got {top})")
    if not base_dir.is_dir():
        raise FileNotFoundError(f"Directory does not exist: {base_dir}")
    if not cand_dir.is_dir():
        raise FileNotFoundError(f"Directory does not exist: {cand_dir}")

    base_manifest = _load_manifest(base_dir)
    cand_manifest = _load_manifest(cand_dir)
    notes: list[str] = []
    allowed_checks = _resolve_checks(
        check_filter,
        _as_str(base_manifest.get("path_delay_type")),
        _as_str(cand_manifest.get("path_delay_type")),
        notes,
    )

    base = _load_run(base_dir, allowed_checks, base_manifest)
    cand = _load_run(cand_dir, allowed_checks, cand_manifest)
    has_both_cells = base["cell_count"] is not None and cand["cell_count"] is not None

    for label, run in (("base", base), ("cand", cand)):
        if run["timing"] is not None and run["timing"] != "current":
            notes.append(f"{label} manifest timing={run['timing']} (not current)")
        if run["provenance"] is False:
            notes.append(f"{label} compiled without -provenance")
        cap = run["path_max_paths"]
        if cap is not None and run["violating_paths"] >= cap and cap > 0:
            notes.append(
                f"{label} violating paths saturated at exported cap ({cap}); sample TNS is a lower bound"
            )
    if base["path_max_paths"] != cand["path_max_paths"]:
        notes.append(
            f"path_max_paths differs (base={base['path_max_paths']}, cand={cand['path_max_paths']})"
        )

    compare_origin_timing = base["has_origin_timing"] and cand["has_origin_timing"]
    compare_origin_cells = base["has_cell_origin"] and cand["has_cell_origin"]
    compare_inst_timing = base["has_instance_timing"] and cand["has_instance_timing"]
    compare_inst_cells = base["has_cell_inst"] and cand["has_cell_inst"]
    if not compare_origin_timing and not compare_origin_cells and (
        base["has_origin_timing"]
        or cand["has_origin_timing"]
        or base["has_cell_origin"]
        or cand["has_cell_origin"]
    ):
        notes.append("by_rtl_origin omitted: RTL origin attribution is missing on one side")
    if not compare_inst_timing and not compare_inst_cells and (
        base["has_instance_timing"]
        or cand["has_instance_timing"]
        or base["has_cell_inst"]
        or cand["has_cell_inst"]
    ):
        notes.append(
            "by_rtl_instance omitted: RTL instance attribution requires cells + provenance on both sides"
        )

    summary = {
        "check_filter": check_filter,
        "base_dir": base["dir"],
        "cand_dir": cand["dir"],
        "design": cand["design"] or base["design"],
        "base_timing": base["timing"],
        "cand_timing": cand["timing"],
        "base_provenance": base["provenance"],
        "cand_provenance": cand["provenance"],
        "base_path_max_paths": base["path_max_paths"],
        "cand_path_max_paths": cand["path_max_paths"],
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
        "delta_cells": cand["cell_count"] - base["cell_count"] if has_both_cells else None,
        "base_area_um2": base["total_area_um2"],
        "cand_area_um2": cand["total_area_um2"],
        "delta_area_um2": _opt_delta(cand["total_area_um2"], base["total_area_um2"])
        if has_both_cells
        else None,
        "notes": notes,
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

    regressed.sort(key=lambda r: (r["delta_ns"], r["check"], r["endpoint"]))
    improved.sort(key=lambda r: (-r["delta_ns"], r["check"], r["endpoint"]))
    new_endpoints.sort(
        key=lambda r: (
            r["cand_slack_ns"] if r["cand_slack_ns"] is not None else float("inf"),
            r["check"],
            r["endpoint"],
        )
    )
    resolved_endpoints.sort(
        key=lambda r: (
            r["base_slack_ns"] if r["base_slack_ns"] is not None else float("inf"),
            r["check"],
            r["endpoint"],
        )
    )

    by_rtl_origin = _merge_provenance(
        base["origin_paths"],
        cand["origin_paths"],
        base["cell_origin_stats"],
        cand["cell_origin_stats"],
        compare_timing=compare_origin_timing,
        base_has_cells=base["has_cell_origin"],
        cand_has_cells=cand["has_cell_origin"],
    )
    by_rtl_instance = _merge_provenance(
        base["inst_paths"],
        cand["inst_paths"],
        base["cell_inst_stats"],
        cand["cell_inst_stats"],
        compare_timing=compare_inst_timing,
        base_has_cells=base["has_cell_inst"],
        cand_has_cells=cand["has_cell_inst"],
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
        "Summary (over exported paths):",
        f"  WNS (ns)        : {_fmt_num(s['base_wns_ns'])} -> {_fmt_num(s['cand_wns_ns'])} ({_fmt_num(s['delta_wns_ns'], signed=True)})",
        f"  Sample TNS (ns) : {_fmt_num(s['base_tns_ns'])} -> {_fmt_num(s['cand_tns_ns'])} ({_fmt_num(s['delta_tns_ns'], signed=True)})",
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
    if s["notes"]:
        lines.append("Notes:")
        for note in s["notes"]:
            lines.append(f"  - {note}")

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
            parts = []
            if r["delta_violating_paths"] is not None:
                parts.append(
                    f"wns {_fmt_num(r['base_wns_ns'])}->{_fmt_num(r['cand_wns_ns'])} ({_fmt_num(r['delta_wns_ns'], signed=True)} ns)"
                )
                parts.append(
                    f"viol {r['base_violating_paths']}->{r['cand_violating_paths']} ({r['delta_violating_paths']:+d})"
                )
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
        default="setup",
        help="Filter paths by timing check type (default: setup)",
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
    if args.top < 0:
        parser.error(f"--top must be non-negative (got {args.top})")
    try:
        result = diff_runs(args.base_dir, args.cand_dir, check_filter=args.check, top=args.top)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        print(format_report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
