"""Replay a trusted, single-file RTL edit with a fixed SDC and optional RTL VCDs."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

TOPOLOGIES = "auto ripple hc ks sk bk sparse sparse4 csel cskip cskip_short csum".split()
OBJECTIVES = {"area": "area_um2", "power": "mean_total_w", "leakage": "mean_leakage_w"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def number(value, name):
    require(type(value) in (float, int) and math.isfinite(value) and value >= 0,
            f"missing, negative or non-finite {name}")
    return value


def digest(path):
    with path.open("rb") as stream:
        result = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
        return result.hexdigest()


def word(value):
    text = str(value)
    require(text and not any(c in text for c in "{}\\\r\n\0"), f"unsafe Tcl word {text!r}")
    return "{" + text + "}"


def flow(args, rtl, topology, traces):
    top = word(args.top)
    libraries = " ".join(word(lib) for lib in args.liberty)
    lines = [
        'proc save {name data} {set f [open $name w]; puts $f $data; close $f}',
        f"read_liberty {libraries}",
        f"save rtl.json [as_json check_equivalence -init unknown -timeout {args.timeout} "
        f"{word(args.gold)} {word(rtl)} -top {top}]",
        f"set_app_var adder_topology {topology}",
        f"compile {word(rtl)} -top {top} -sdc {word(args.sdc)} -effort medium -provenance",
        "update_timing",
        "save timing.json [as_json check_timing]",
        "save qor.json [as_json report_qor]",
        "save area.json [as_json report_area]",
        f"save mapped.json [as_json check_equivalence -timeout {args.timeout}]",
    ]
    if not traces:
        lines.append("write_design_tables cells -format csv -tables {cells lib_cells}")
    for index, vcd in enumerate(traces):
        lines.extend([
            "reset_switching_activity",
            f"save power{index}.json [as_json report_power -vcd {word(vcd)} "
            f"-vcd_rtl -vcd_scope {word(args.scope)}]",
            f"write_design_tables cells{index} -format csv -tables {{cells lib_cells}}",
        ])
    return "\n".join(lines) + "\n"


def report(folder, name, command):
    envelope = json.loads((folder / f"{name}.json").read_text())
    require(envelope["structured"] is True and envelope["command"] == command,
            f"{name} needs structured {command} output")
    for message in envelope["messages"]:
        require(message.get("id") != "STA-301", "registers without clock coverage")
    return envelope["data"]


def measure_power(power, path, scope, cells):
    activity = power["activity"]
    coverage = activity.get("vcd_coverage")
    require(activity["kind"] == "vcd" and activity["path"] == str(path)
            and power["mode"] == "time_based", "unexpected workload or power mode")
    require(coverage and coverage.get("rtl"), "need a Boson build with RTL VCD coverage")
    require(coverage["scope"] == scope.replace("/", "."), "wrong VCD scope")
    require(coverage["signals_declared"] == coverage["signals_resolved"] > 0,
            "empty scope or unresolved signals")
    rtl = coverage["rtl"]
    require(rtl["primary_inputs"] == rtl["primary_inputs_matched"] > 0
            and rtl["registers"] == rtl["registers_matched"]
            and rtl["unresolved_map_targets"] == 0, "incomplete RTL activity coverage")
    require(power["leakage_cells"]["with_data"] == cells, "missing Liberty leakage data")
    dynamic = number(power["dynamic_w"], "dynamic power")
    leakage = number(power["leakage_w"], "leakage")
    total = number(power["total_w"], "total power")
    require(math.isclose(total, dynamic + leakage), "inconsistent power components")
    return dict(total_w=total, leakage_w=leakage, dynamic_w=dynamic)


def cell_costs(folder, area, power=None):
    """Reconcile exclusive source groups, keeping unowned power and unknown RTL visible."""
    with (folder / "lib_cells.csv").open(newline="") as stream:
        gates = {row["lib_cell_id"]: row["clock_gating_cell"] for row in csv.DictReader(stream)}
    groups = {}
    with (folder / "cells.csv").open(newline="") as stream:
        rows = csv.DictReader(stream)
        # Earlier table versions contained placeholder zero power columns.
        attributed = power is not None and "internal_power_w" in rows.fieldnames
        for row in rows:
            gate = gates[row["lib_cell_id"]]
            require(not (power and gate), "validate gated clock activity before scoring")
            source = row["rtl_origin"] or None
            group = groups.setdefault(source, dict(rtl_origin=source, cells=0, area_um2=0.0))
            group["cells"] += 1
            value = number(float(row["area_um2"]), "cell area")
            require(value > 0, "cell without positive area")
            group["area_um2"] += value
            if attributed:
                for name in ("static_power_w", "internal_power_w", "switching_power_w"):
                    value = number(float(row[name]), name)
                    group[name] = group.get(name, 0.0) + value

    def total(key):
        return math.fsum(group[key] for group in groups.values())

    require(total("cells") == area["cell_count"] and
            math.isclose(total("area_um2"), area["total_area_um2"], rel_tol=1e-5),
            "area or cell count does not reconcile")
    result = {"by_origin": list(groups.values())}
    if attributed:
        residual = json.loads((folder / "manifest.json").read_text())["unowned_switching"]
        result["unowned_switching"] = residual
        unowned = math.fsum(number(residual[k], k) for k in ("clock_w", "input_w", "undriven_w"))
        for key, expected in (("static_power_w", power["leakage_w"]),
                              ("internal_power_w", power["internal_w"]),
                              ("switching_power_w", power["switching_w"] - unowned)):
            require(math.isclose(total(key), expected, rel_tol=1e-5, abs_tol=1e-18),
                    f"{key} attribution does not reconcile")
    return result


def collect(folder, traces, scope):
    for name in ("rtl", "mapped"):
        verdict = report(folder, name, "check_equivalence")["verdict"]
        require(verdict == "EQUIVALENT", f"{name} equivalence {verdict}")
    timing = report(folder, "timing", "check_timing")
    require(timing["checked"] and timing["clean"] is True, "inspect timing.json warnings")
    q = report(folder, "qor", "report_qor")
    require(q["has_timing_data"] and q["endpoints"] > 0 and not q["constraint_read_warning"]
            and q["unresolved_clock_endpoints"] == q["dropped_constraints"]["total"] == 0,
            "incomplete timing coverage")
    require(q["drv"] and all(v == 0 for v in q["drv"].values()), "design rule violations")
    result = {"fingerprint": q["netlist_fingerprint"]}
    for check in ("setup", "hold"):
        require(q[check]["status"] == "MET", f"{check} timing failed")
        result[check + "_wns_ns"] = number(q[check]["wns_ns"], check + " slack")
    area = report(folder, "area", "report_area")
    require(area["total_area_um2"] > 0 and area["cell_count"] > 0, "empty design")
    result["area_um2"] = number(area["total_area_um2"], "area")
    if not traces:
        result.update(cell_costs(folder / "cells", area))
    measurements = {}
    for index, (name, path) in enumerate(traces.items()):
        power = report(folder, f"power{index}", "report_power")
        measurements[name] = measure_power(power, path, scope, area["cell_count"])
        measurements[name].update(cell_costs(folder / f"cells{index}", area, power))
    if measurements:
        result["workloads"] = measurements
        for metric in ("total_w", "leakage_w"):
            result["mean_" + metric] = math.fsum(m[metric] for m in measurements.values()) / len(measurements)
    return result


def replay(args, label, rtl, topology, traces):
    folder = args.out / label
    folder.mkdir()
    (folder / "flow.tcl").write_text(flow(args, rtl, topology, traces.values()))
    with (folder / "run.log").open("w") as log:
        subprocess.run([args.boson, "flow.tcl"], cwd=folder, stdout=log,
                       stderr=subprocess.STDOUT, timeout=args.timeout, check=True)
    with (folder / "run.log").open(errors="replace") as log:
        require(not any("STA-301" in line for line in log), f"missing register clocks in {label}")
    return dict(topology=topology, **collect(folder, traces, args.scope))


def compare(args):
    if args.track == "rtl":
        require(args.topology == "auto", "rtl track fixes adder_topology at auto")
    if args.objective != "area":
        require(args.workload, "power and leakage need workload traces")
    gold_traces, candidate_traces = {}, {}
    for name, original, revised in args.workload:
        require(name and name not in gold_traces, "workload names must be unique and nonempty")
        gold_traces[name] = Path(original).resolve()
        candidate_traces[name] = Path(revised).resolve()
    inputs = [args.gold, args.candidate, args.sdc, *args.liberty,
              *gold_traces.values(), *candidate_traces.values()]
    hashes = {str(p): digest(p) for p in inputs}
    baseline = replay(args, "baseline", args.gold, "auto", gold_traces)
    candidate = replay(args, "candidate", args.candidate, args.topology, candidate_traces)
    require(all(digest(Path(p)) == h for p, h in hashes.items()), "inputs changed during replay")
    metric = OBJECTIVES[args.objective]
    return dict(track=args.track, objective=args.objective, metric=metric, inputs_sha256=hashes,
                top=args.top, scope=args.scope, liberty=list(map(str, args.liberty)),
                traces={name: [str(path), str(candidate_traces[name])] for name, path in gold_traces.items()},
                baseline=baseline, candidate=candidate, saving=baseline[metric] - candidate[metric])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--boson", default="boson", help="PATH command or absolute executable")
    parser.add_argument("--top", required=True)
    for option in ("gold", "candidate", "sdc"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--liberty", type=Path, required=True, nargs="+")
    parser.add_argument("--objective", choices=OBJECTIVES, required=True)
    parser.add_argument("--track", choices=["rtl", "joint"], required=True)
    parser.add_argument("--topology", choices=TOPOLOGIES, default="auto")
    parser.add_argument("--scope", help="DUT path in each VCD (default --top)")
    parser.add_argument("--workload", nargs=3, action="append", default=[],
                        metavar=("NAME", "GOLD_VCD", "CANDIDATE_VCD"))
    parser.add_argument("--timeout", type=int, default=300, help="seconds per full run")
    parser.add_argument("--out", type=Path, required=True, help="new directory for logs and reports")
    args = parser.parse_args()
    args.gold, args.candidate, args.sdc = (p.resolve() for p in (args.gold, args.candidate, args.sdc))
    args.liberty = [p.resolve() for p in args.liberty]
    args.scope = args.scope or args.top
    try:
        require(args.timeout > 0, "timeout must be positive")
        executable = shutil.which(args.boson)
        require(executable, f"cannot find {args.boson}")
        args.boson = str(Path(executable).absolute())
        args.out.mkdir(parents=True)
        result = compare(args)
    except (ValueError, OSError, KeyError, TypeError, csv.Error, subprocess.SubprocessError) as error:
        print(json.dumps(dict(status="unscored", reason=str(error))), file=sys.stderr)
        return 1
    output = json.dumps(dict(status="eligible", **result), indent=2, allow_nan=False)
    (args.out / "score.json").write_text(output + "\n")
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
