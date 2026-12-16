"""Replay a trusted, single-file RTL edit with a fixed SDC and optional RTL VCDs."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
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
    def output(name):
        return f"[file join [file dirname [info script]] {name}]"

    top = word(args.top)
    libraries = " ".join(word(lib) for lib in args.liberty)
    lines = [
        'proc save {name data} {set f [open $name w]; puts $f $data; close $f}',
        f"read_liberty {libraries}",
        f"save {output('rtl.json')} [as_json check_equivalence -init {args.init} -timeout {args.timeout} "
        f"{word(args.gold)} {word(rtl)} -top {top}]",
        f"set_app_var adder_topology {topology}",
        f"compile {word(rtl)} -top {top} -sdc {word(args.sdc)} -effort medium -provenance",
        "update_timing",
        f"write_sdc {output('constraints.sdc')}",
        f"save {output('timing.status')} [report_timing_status -quiet]",
        f"save {output('timing.json')} [as_json check_timing]",
        f"save {output('qor.json')} [as_json report_qor]",
        f"save {output('area.json')} [as_json report_area]",
        f"save {output('mapped.json')} [as_json check_equivalence -init {args.init} -timeout {args.timeout}]",
    ]
    if not traces:
        lines.append(f"write_design_tables {output('cells')} -format csv -tables {{cells lib_cells}}")
    for index, vcd in enumerate(traces):
        lines.extend([
            "reset_switching_activity",
            f"save {output(f'power{index}.json')} [as_json report_power -vcd {word(vcd)} "
            f"-vcd_rtl -vcd_scope {word(args.scope)}]",
            f"write_design_tables {output(f'cells{index}')} -format csv -tables {{cells lib_cells}}",
        ])
    return "\n".join(lines) + "\n"


def report(folder, name, command):
    envelope = json.loads((folder / f"{name}.json").read_text())
    require(envelope["structured"] is True and envelope["command"] == command,
            f"{name} needs structured {command} output")
    for message in envelope["messages"]:
        require(message.get("id") != "STA-301", "registers without clock coverage")
    return envelope["data"]


def check_activity(power, path, scope, cells):
    activity = power["activity"]
    coverage = activity.get("vcd_coverage")
    require(activity["kind"] == "vcd" and activity["path"] == str(path)
            and power["mode"] == "time_based", "unexpected workload or power mode")
    require(coverage and coverage.get("rtl"), "need a Boson build with RTL VCD coverage")
    require(coverage["scope"] == scope.replace("/", "."), "wrong VCD scope")
    rtl = coverage["rtl"]
    counts = [coverage["signals_declared"], coverage["signals_resolved"], rtl["primary_inputs"],
              rtl["primary_inputs_matched"], rtl["registers"], rtl["registers_matched"],
              rtl["unresolved_map_targets"]]
    require(all(type(n) is int and n >= 0 for n in counts), "missing VCD counts")
    require(coverage["signals_declared"] == coverage["signals_resolved"] > 0,
            "empty scope or unresolved signals")
    require(rtl["primary_inputs"] == rtl["primary_inputs_matched"] > 0
            and rtl["registers"] == rtl["registers_matched"]
            and rtl["unresolved_map_targets"] == 0, "incomplete RTL activity coverage")
    require(power["leakage_cells"]["with_data"] == cells, "missing Liberty leakage data")


def power_components(power, objective):
    leakage = number(power["leakage_w"], "leakage")
    if objective == "leakage":
        return dict(leakage_w=leakage)
    internal = number(power["internal_w"], "internal power")
    switching = number(power["switching_w"], "switching power")
    dynamic = number(power["dynamic_w"], "dynamic power")
    total = number(power["total_w"], "total power")
    require(math.isclose(dynamic, internal + switching), "inconsistent dynamic power")
    require(math.isclose(total, dynamic + leakage), "inconsistent total power")
    return dict(total_w=total, leakage_w=leakage, dynamic_w=dynamic,
                internal_w=internal, switching_w=switching)


def group_cells(folder, fields):
    with (folder / "lib_cells.csv").open(newline="") as stream:
        gates = {row["lib_cell_id"]: row["clock_gating_cell"] for row in csv.DictReader(stream)}
    groups = {}
    with (folder / "cells.csv").open(newline="") as stream:
        rows = csv.DictReader(stream)
        if fields:
            require("internal_power_w" in (rows.fieldnames or []), "need attributed power tables")
        for line, row in enumerate(rows, 2):
            gate = gates[row["lib_cell_id"]]
            require(not (fields and gate), "validate gated clock activity before scoring")
            source = row["rtl_origin"] or None
            group = groups.setdefault(source, dict(rtl_origin=source, cells=0))
            group["cells"] += 1
            for key in ("area_um2", *fields):
                require(row[key], f"missing {key} in {folder}/cells.csv line {line}")
                # Liberty internal energy is signed. Its cell contributions must
                # still sum to the independently checked design component.
                value = float(row[key])
                if key == "internal_power_w":
                    require(math.isfinite(value), f"non-finite {key}")
                else:
                    number(value, key)
                require(key != "area_um2" or value > 0, "cell without positive area")
                group[key] = group.get(key, 0.0) + value
    return list(groups.values())


def cell_costs(folder, area, components=None):
    fields = {}
    if components:
        fields["static_power_w"] = components["leakage_w"]
    if components and "total_w" in components:
        fields["internal_power_w"] = components["internal_w"]
        fields["switching_power_w"] = components["switching_w"]
    groups = group_cells(folder, fields)

    def total(key):
        return math.fsum(group[key] for group in groups)

    require(total("cells") == area["cell_count"] and
            math.isclose(total("area_um2"), area["total_area_um2"], rel_tol=1e-5),
            "area or cell count does not reconcile")
    result = {"by_origin": groups}
    unowned = 0
    if "switching_power_w" in fields:
        residual = json.loads((folder / "manifest.json").read_text())["unowned_switching"]
        result["unowned_switching"] = residual
        unowned = math.fsum(number(residual[k], k) for k in ("clock_w", "input_w", "undriven_w"))
    for key, expected in fields.items():
        actual = total(key) + (unowned if key == "switching_power_w" else 0)
        require(math.isclose(actual, expected, rel_tol=1e-5, abs_tol=1e-18),
                f"{key} attribution does not reconcile")
    return result


def collect(folder, traces, scope, objective):
    for name in ("rtl", "mapped"):
        verdict = report(folder, name, "check_equivalence")["verdict"]
        require(verdict == "EQUIVALENT", f"{name} equivalence {verdict}")
    require((folder / "timing.status").read_text().strip() == "complete", "incomplete timing")
    timing = report(folder, "timing", "check_timing")
    require(timing["checked"] and timing["clean"] is True, "inspect timing.json warnings")
    q = report(folder, "qor", "report_qor")
    require(q["has_timing_data"] and q["endpoints"] > 0 and not q["constraint_read_warning"]
            and q["unresolved_clock_endpoints"] == q["dropped_constraints"]["total"] == 0,
            "incomplete timing coverage")
    require(q["drv"] and all(v == 0 for v in q["drv"].values()), "design rule violations")
    for key in ("mpw_violations", "min_period_violations"):
        require(q[key] in (0, None), key)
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
        check_activity(power, path, scope, area["cell_count"])
        components = power_components(power, objective)
        costs = cell_costs(folder / f"cells{index}", area, components)
        measurements[name] = dict(**components, **costs)
    if measurements:
        result["workloads"] = measurements
        metrics = ("leakage_w",) if objective == "leakage" else ("total_w", "leakage_w")
        for metric in metrics:
            result["mean_" + metric] = math.fsum(m[metric] for m in measurements.values()) / len(measurements)
    return result


def replay(args, label, rtl, topology, traces):
    folder = args.out.resolve() / label
    folder.mkdir()
    script = folder / "flow.tcl"
    script.write_text(flow(args, rtl, topology, traces.values()))
    with (folder / "run.log").open("w") as log:
        # SDC source commands resolve relative to the invoking project directory.
        subprocess.run([args.boson, "--strict", script], stdout=log,
                       stderr=subprocess.STDOUT, timeout=args.timeout, check=True)
    with (folder / "run.log").open(errors="replace") as log:
        require(not any("STA-301" in line for line in log), f"missing register clocks in {label}")
    return dict(topology=topology, **collect(folder, traces, args.scope, args.objective))


def constraints(folder):
    lines = (folder / "constraints.sdc").read_text().splitlines()
    commands = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]
    require(commands, "no applied constraints")
    return commands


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
    inputs = [Path(args.boson), args.gold, args.candidate, args.sdc, *args.liberty,
              *gold_traces.values(), *candidate_traces.values()]
    hashes = {str(p): digest(p) for p in inputs}
    baseline = replay(args, "baseline", args.gold, "auto", gold_traces)
    candidate = replay(args, "candidate", args.candidate, args.topology, candidate_traces)
    require(constraints(args.out / "baseline") == constraints(args.out / "candidate"),
            "applied constraints differ, inspect constraints.sdc")
    require(all(digest(Path(p)) == h for p, h in hashes.items()), "inputs changed during replay")
    metric = OBJECTIVES[args.objective]
    return dict(track=args.track, objective=args.objective, metric=metric, inputs_sha256=hashes,
                boson=args.boson, init=args.init, gold=str(args.gold), candidate_rtl=str(args.candidate),
                sdc=str(args.sdc), top=args.top, scope=args.scope, liberty=list(map(str, args.liberty)),
                traces={name: [str(path), str(candidate_traces[name])] for name, path in gold_traces.items()},
                baseline=baseline, candidate=candidate, saving=baseline[metric] - candidate[metric])


def summary(score):
    """Keep design totals distinct from attribution in the search loop."""
    brief = {key: score[key] for key in ("status", "objective", "track", "init", "metric", "saving")}
    for side in ("baseline", "candidate"):
        run = score[side]
        keys = ("topology", "fingerprint", "area_um2", "setup_wns_ns", "hold_wns_ns",
                "mean_total_w", "mean_leakage_w")
        brief[side] = {k: run[k] for k in keys if k in run}
        if "workloads" in run:
            brief[side]["workloads"] = {
                name: {k: data[k] for k in ("total_w", "leakage_w") if k in data}
                for name, data in run["workloads"].items()
            }
    return brief


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--boson", default=os.environ.get("BOSON_BIN", "boson"), help="PATH command or absolute executable")
    parser.add_argument("--top", required=True)
    for option in ("gold", "candidate", "sdc"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--liberty", type=Path, required=True, action="extend", nargs="+")
    parser.add_argument("--objective", choices=OBJECTIVES, required=True)
    parser.add_argument("--track", choices=["rtl", "joint"], required=True)
    parser.add_argument("--topology", choices=TOPOLOGIES, default="auto")
    parser.add_argument("--scope", help="DUT path in each VCD (default --top)")
    parser.add_argument("--workload", nargs=3, action="append", default=[],
                        metavar=("NAME", "GOLD_VCD", "CANDIDATE_VCD"))
    parser.add_argument("--timeout", type=int, default=300, help="seconds per full run")
    parser.add_argument("--summary", action="store_true",
                        help="print only design costs and timing, keeping the full score.json on disk")
    parser.add_argument("--out", type=Path, required=True, help="new directory for logs and reports")
    parser.add_argument("--init", choices=("unknown", "zero"), default="unknown",
                        help="initial state assumption for both proofs")
    return parser.parse_args(argv)


def main():
    args = parse_args()
    args.gold, args.candidate, args.sdc = (p.resolve() for p in (args.gold, args.candidate, args.sdc))
    args.liberty = [p.resolve() for p in args.liberty]
    args.scope = args.scope or args.top
    try:
        require(args.timeout > 0, "timeout must be positive")
        executable = shutil.which(args.boson)
        require(executable, f"cannot find {args.boson}")
        args.boson = str(Path(executable).resolve(strict=True))
        args.out.mkdir(parents=True)
        result = compare(args)
    except (ValueError, OSError, KeyError, TypeError, csv.Error, subprocess.SubprocessError) as error:
        print(json.dumps(dict(status="unscored", reason=str(error))), file=sys.stderr)
        return 1
    score = dict(status="eligible", **result)
    output = json.dumps(score, indent=2, allow_nan=False)
    (args.out / "score.json").write_text(output + "\n")
    print(json.dumps(summary(score), allow_nan=False) if args.summary else output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
