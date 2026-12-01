#!/usr/bin/env python3
"""List the multi-bit register cells a set of Liberty files declares, and check them
against what boson reports for the same files.

The census reads the Liberty text only. For every sequential cell it records how the
cell is modelled (`ff_bank`, several `ff` groups, a multi-bit `statetable`, a single
`ff`), its width in bits, and its flavor: scan or not, asynchronous clear and preset,
clock edge, dont_use. boson banks onto `ff_bank` cells; the other models are the ones
to look at first.

    multibit_census.py lib1.lib [lib2.lib.gz ...]
    multibit_census.py <libs...> --report-lib mb_debug/lib.rpt --boson-log mb_debug/banking.rpt

--report-lib takes the output of boson's `report_lib` and reports multi-bit cells boson
did not load, did not see as sequential, or holds as dont_use (each cell is looked up
under its own library). --boson-log takes a log
(or the redirected output) of `bank_multibit_flops -report_only` and compares the bank
widths in its SYN-802 summary with the widths the Liberty files declare.
`multibit_debug.tcl` writes both files.

Writes `multibit_census.json` (names your cells; stays local) and
`multibit_summary.json` (counts only: no library, cell or pin names). Exits 1 when a
check against boson finds something.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "liberty"))
from shape_census import read_tree, walk  # noqa: E402

SCAN_SIGNALS = ("test_scan_in", "test_scan_enable", "test_scan_out", "test_scan_clock")


def read_text(path: Path) -> str:
    if path.suffix == ".gz":
        return gzip.open(path, "rt", errors="replace").read()
    return path.read_text(errors="replace")


def width_of(arg: str) -> int:
    try:
        return int(float(arg.strip().strip('"')))
    except ValueError:
        return 0


def cell_info(cell, library: str, path: Path) -> dict | None:
    """One sequential cell's model, width and flavor; None for a cell with no flop."""
    kids = cell.children
    ffs = [g for g in kids if g.head == "ff"]
    banks = [g for g in kids if g.head == "ff_bank"]
    tables = [g for g in kids if g.head == "statetable"]
    table_nodes = tables[0].args[1].split() if tables and len(tables[0].args) > 1 else []
    if banks:
        model, width, state = "ff_bank", width_of(banks[0].args[2]) if len(banks[0].args) > 2 else 0, banks[0]
    elif len(ffs) >= 2:
        model, width, state = "ff groups", len(ffs), ffs[0]
    elif len(table_nodes) >= 2 and not ffs:
        model, width, state = "statetable", len(table_nodes), None
    elif ffs:
        model, width, state = "ff", 1, ffs[0]
    elif tables and not any(g.head in ("latch", "latch_bank") for g in kids):
        model, width, state = "statetable", 1, None
    else:
        return None
    scan = any(g.head == "test_cell" for g in kids) or any(
        g.attrs.get("signal_type", "").startswith(SCAN_SIGNALS)
        or g.attrs.get("nextstate_type", "") in ("scan_in", "scan_enable")
        for g in walk(cell) if g.head == "pin")
    clocked = state.attrs.get("clocked_on", "").replace(" ", "").strip('"') if state else ""
    while clocked.startswith("(") and clocked.endswith(")"):
        clocked = clocked[1:-1]
    return {
        "file": str(path), "library": library, "cell": cell.args[0] if cell.args else "", "line": cell.line,
        "model": model, "width": width, "scan": scan,
        "clear": bool(state and "clear" in state.attrs), "preset": bool(state and "preset" in state.attrs),
        "falling_edge": clocked.startswith("!") or clocked.endswith("'"),
        "dont_use": cell.attrs.get("dont_use", "") == "true",
        "dont_touch": cell.attrs.get("dont_touch", "") == "true",
        "area": cell.attrs.get("area", ""),
    }


def flavor(c: dict) -> str:
    """The properties two cells must share for one to replace the other."""
    control = ("clear" if c["clear"] else "") + ("+preset" if c["preset"] else "")
    return ", ".join([
        "scan" if c["scan"] else "non-scan",
        control.lstrip("+") or "no async",
        "falling edge" if c["falling_edge"] else "rising edge",
    ])


def census(paths: list[Path]) -> dict:
    files, cells, problems = [], [], []
    for path in paths:
        root = read_tree(read_text(path))
        lib = next((g for g in root.children if g.head == "library"), None)
        if lib is None:
            problems.append({"file": str(path), "problem": "no library group"})
            continue
        name = lib.args[0] if lib.args else ""
        found = [i for i in (cell_info(g, name, path) for g in lib.children if g.head == "cell") if i]
        files.append({"file": str(path), "library": name,
                      "cells": sum(g.head == "cell" for g in lib.children),
                      "flop_cells": len(found), "multibit_cells": sum(c["width"] != 1 for c in found)})
        cells += found
    return {"files": files, "cells": cells, "problems": problems}


def classes(cells: list[dict]) -> list[dict]:
    """Multi-bit cells grouped by model, width and flavor."""
    by = collections.defaultdict(list)
    for c in cells:
        if c["width"] != 1:
            by[(c["model"], c["width"], flavor(c))].append(c)
    return [{"model": m, "width": w, "flavor": f, "cells": len(cs),
             "dont_use": sum(c["dont_use"] or c["dont_touch"] for c in cs),
             "examples": [c["cell"] for c in cs[:3]]}
            for (m, w, f), cs in sorted(by.items())]


def flavors(cells: list[dict]) -> list[dict]:
    """For each single-bit flop flavor, the ff_bank widths the library offers for it."""
    singles = collections.Counter(flavor(c) for c in cells if c["width"] == 1)
    widths = collections.defaultdict(set)
    for c in cells:
        if c["model"] == "ff_bank" and c["width"] > 1 and not (c["dont_use"] or c["dont_touch"]):
            widths[flavor(c)].add(c["width"])
    return [{"flavor": f, "single_bit_cells": n, "ff_bank_widths": sorted(widths.get(f, ()))}
            for f, n in sorted(singles.items())]


def parse_report_lib(text: str) -> dict[str, dict[str, set[str]]] | None:
    """Library -> cell -> the attribute letters boson's report_lib prints for it (more
    than one entry when two sections of the same library disagree). None when the text
    holds no cell table: the command failed or the file is not a report_lib output."""
    out, library, in_table, tables = {}, "", False, 0
    for line in text.splitlines():
        m = re.match(r"\s*Library:\s*(\S+)", line)
        if m:
            library, in_table = m.group(1), False
            continue
        if re.match(r"\s*Cell\s+Area\s+Pins", line):
            in_table, tables = False, tables + 1
            continue
        if set(line.strip()) == {"-"}:
            in_table = True
            continue
        if not line.strip():
            in_table = False
            continue
        if in_table:
            parts = line.split()
            if len(parts) >= 3:
                out.setdefault(library, {}).setdefault(parts[0], set()).add("".join(parts[3:]))
    return out if tables else None


def report_attrs(report_lib: dict, c: dict) -> set[str] | None:
    """What report_lib says about one Liberty cell: its attribute strings, or None when
    boson did not list it. A cell is looked up in its own library; when report_lib has
    no section of that name, in every section."""
    if c["library"] in report_lib:
        return report_lib[c["library"]].get(c["cell"])
    found = [lib[c["cell"]] for lib in report_lib.values() if c["cell"] in lib]
    return set().union(*found) if found else None


def parse_banking(text: str) -> dict | None:
    """The SYN-802 summary of bank_multibit_flops: usable bank widths, the multi-bit
    cells boson cannot use, and the reasons flops stay single-bit."""
    start = next((i for i, line in enumerate(text.splitlines()) if "(SYN-802)" in line), None)
    if start is None:
        return None
    lines = text.splitlines()[start:]
    block = [lines[0]] + [x for x in _indented(lines[1:])]
    out = {"summary": lines[0].strip(), "mission_widths": None, "scan_widths": None,
           "no_ff_bank_cells": False, "cannot_use": [], "left_single_bit": []}
    section = ""
    for line in block[1:]:
        s = line.strip()
        m = re.match(r"library bank widths: mission (.+); scan (.+)", s)
        if m:
            out["mission_widths"], out["scan_widths"] = (
                [] if g == "none" else [int(x) for x in g.split(",")] for g in m.groups())
        elif "no multi-bit ff_bank cells at all" in s:
            out["no_ff_bank_cells"] = True
        elif s.startswith("library declares"):
            section = "cannot_use"
        elif s == "left single-bit:":
            section = "left_single_bit"
        elif line.startswith("    ") and section:
            out[section].append(s)
        else:
            section = ""
    return out


def _indented(lines):
    for line in lines:
        if not line.startswith("  "):
            return
        yield line


def check(cells: list[dict], report_lib: dict | None, banking: dict | None) -> list[str]:
    findings = []
    multi = [c for c in cells if c["width"] != 1]
    banned = set()                      # (library, cell) boson holds as dont_use
    if report_lib is not None:
        for c in multi:
            seen = report_attrs(report_lib, c)
            if seen is None:
                findings.append(f"NOT LOADED: {c['cell']} ({c['model']}, {c['width']} bits, {c['file']}:{c['line']}) "
                                "is in the Liberty file but not in boson's report_lib")
                continue
            if len(seen) > 1:
                findings.append(f"AMBIGUOUS IN REPORT: {c['cell']} ({c['width']} bits) is listed more than once "
                                "with different attributes; two loaded libraries share its name")
            if any("d" in attrs for attrs in seen):
                banned.add((c["library"], c["cell"]))
            if all("s" not in attrs for attrs in seen):
                findings.append(f"NOT SEQUENTIAL IN BOSON: {c['cell']} ({c['model']}, {c['width']} bits)")
            elif len(seen) == 1 and (c["library"], c["cell"]) in banned and not c["dont_use"]:
                findings.append(f"DONT_USE IN SESSION: {c['cell']} ({c['width']} bits) is banned by a set_dont_use, "
                                "not by the library")
    if banking is not None:
        banks = [c for c in multi if c["model"] == "ff_bank"]
        usable = [c for c in banks if not (c["dont_use"] or c["dont_touch"])
                  and (c["library"], c["cell"]) not in banned]
        for kind, key in (("non-scan", "mission_widths"), ("scan", "scan_widths")):
            want = sorted({c["width"] for c in usable if c["scan"] == (kind == "scan")})
            have = banking[key] or []
            missing = [w for w in want if w not in have]
            if missing:
                findings.append(f"WIDTH NOT USABLE: the Liberty files declare {kind} ff_bank cells of "
                                f"{', '.join(map(str, missing))} bits, but boson lists {kind} bank widths "
                                f"{', '.join(map(str, have)) or 'none'}")
        if banking["no_ff_bank_cells"] and banks:
            findings.append(f"NO BANKS SEEN: boson found no multi-bit ff_bank cell, but the Liberty files declare "
                            f"{len(banks)}; check which files the flow passes to read_liberty")
        findings += [f"CANNOT USE: {line}" for line in banking["cannot_use"]]
    other = collections.Counter(c["model"] for c in multi if c["model"] != "ff_bank")
    for model, n in sorted(other.items()):
        findings.append(f"NOT AN FF_BANK: {n} multi-bit cell(s) are modelled as '{model}'; boson banks onto ff_bank cells")
    return findings


def leading_count(lines: list[str]) -> int:
    """The sum of the counts that start SYN-802's detail rows ("3 plain D flop ...")."""
    return sum(int(m.group(1)) for m in (re.match(r"(\d+)\b", line) for line in lines) if m)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("libs", nargs="+", type=Path, help="the Liberty files the flow passes to read_liberty")
    ap.add_argument("--report-lib", type=Path, help="output of boson's report_lib (mb_debug/lib.rpt)")
    ap.add_argument("--boson-log", type=Path, help="log of bank_multibit_flops -report_only (mb_debug/banking.rpt)")
    ap.add_argument("--out", type=Path, default=Path("."), help="directory for the two JSON files")
    a = ap.parse_args()

    r = census(a.libs)
    cells = r["cells"]
    for f in r["files"]:
        print(f"{f['file']}: library {f['library']}, {f['cells']} cells, {f['flop_cells']} flop cells, "
              f"{f['multibit_cells']} multi-bit")
    for p in r["problems"]:
        print(f"{p['file']}: {p['problem']}")

    cls = classes(cells)
    print(f"\nMulti-bit cells ({sum(c['cells'] for c in cls)}):")
    print(f"  {'model':11s} {'bits':>4s}  {'flavor':38s} {'cells':>5s} {'dont_use':>8s}  examples")
    for c in cls:
        print(f"  {c['model']:11s} {c['width']:4d}  {c['flavor']:38s} {c['cells']:5d} {c['dont_use']:8d}  "
              f"{', '.join(c['examples'])}")
    if not cls:
        print("  none: these files declare no multi-bit register cell")

    fl = flavors(cells)
    print("\nSingle-bit flop flavors, and the ff_bank widths the library offers for each:")
    print(f"  {'flavor':38s} {'cells':>5s}  ff_bank widths")
    for f in fl:
        print(f"  {f['flavor']:38s} {f['single_bit_cells']:5d}  "
              f"{', '.join(map(str, f['ff_bank_widths'])) or 'none of this flavor'}")

    report_lib = parse_report_lib(a.report_lib.read_text(errors="replace")) if a.report_lib else None
    if a.report_lib and report_lib is None:
        print(f"\n{a.report_lib}: no report_lib cell table found (the command did not run?); "
              "the loaded-cell check is skipped")
    banking = parse_banking(a.boson_log.read_text(errors="replace")) if a.boson_log else None
    if a.boson_log and banking is None:
        print(f"\n{a.boson_log}: no SYN-802 summary found; run bank_multibit_flops -report_only")
    findings = check(cells, report_lib, banking)
    if banking:
        print(f"\nboson: {banking['summary']}")
        for line in banking["left_single_bit"]:
            print(f"  left single-bit: {line}")
    print(f"\nFindings ({len(findings)}):")
    for line in findings:
        print(f"  {line}")
    if not findings:
        print("  none")

    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "multibit_census.json").write_text(json.dumps(
        {**r, "classes": cls, "flavors": fl, "boson_banking": banking, "findings": findings}, indent=1))
    summary = {
        "libraries": len(r["files"]),
        "flop_cells": len(cells),
        "classes": [{k: c[k] for k in ("model", "width", "flavor", "cells", "dont_use")} for c in cls],
        "flavors": fl,
        "boson": None if banking is None else {
            "mission_widths": banking["mission_widths"], "scan_widths": banking["scan_widths"],
            "cannot_use_cells": leading_count(banking["cannot_use"]),
            "left_single_bit_flops": leading_count(banking["left_single_bit"]),
            "left_single_bit_reasons": len(banking["left_single_bit"])},
        "findings": dict(collections.Counter(line.split(":")[0] for line in findings)),
    }
    (a.out / "multibit_summary.json").write_text(json.dumps(summary, indent=1))
    print(f"\n-> {a.out / 'multibit_census.json'} (names your cells), {a.out / 'multibit_summary.json'} (counts only)")
    return 1 if (report_lib is not None or banking is not None) and findings else 0


if __name__ == "__main__":
    sys.exit(main())
