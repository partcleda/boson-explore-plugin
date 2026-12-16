import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cost_probe as probe  # noqa: E402


class CostReplayTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.traces = {"idle": Path("idle.vcd"), "busy": Path("busy.vcd")}
        for stage in ("rtl", "mapped"):
            self.save(stage, "check_equivalence", verdict="EQUIVALENT")
        (self.root / "timing.status").write_text("complete")
        self.save("timing", "check_timing", checked=True, clean=True)
        self.save("qor", "report_qor", min_period_violations=None, mpw_violations=0, endpoints=1, has_timing_data=True,
                  constraint_read_warning=None, unresolved_clock_endpoints=0,
                  dropped_constraints={"total": 0}, drv={"max_fanout": 0},
                  setup={"status": "MET", "wns_ns": 0}, hold={"status": "MET", "wns_ns": 0.1},
                  netlist_fingerprint="demo")
        self.save("area", "report_area", cell_count=1, total_area_um2=2)
        for i, trace in enumerate(self.traces.values()):
            activity = dict(kind="vcd", path=str(trace), vcd_coverage=dict(
                scope="tb.dut", signals_resolved=1, signals_declared=1,
                rtl=dict(primary_inputs=1, primary_inputs_matched=1, registers=0,
                         registers_matched=0, unresolved_map_targets=0)))
            self.save(f"power{i}", "report_power", mode="time_based", activity=activity,
                      leakage_cells={"with_data": 1}, leakage_w=1+i, internal_w=1,
                      switching_w=3, dynamic_w=4, total_w=5+i)
            folder = self.root / f"cells{i}"
            folder.mkdir()
            (folder / "lib_cells.csv").write_text("lib_cell_id,clock_gating_cell\n0,\n")
            (folder / "cells.csv").write_text(
                "lib_cell_id,rtl_origin,area_um2,static_power_w,internal_power_w,switching_power_w\n"
                f"0,,2,{1+i},1,2\n")
            (folder / "manifest.json").write_text(json.dumps({
                "unowned_switching": {"clock_w": 1, "input_w": 0, "undriven_w": 0}}))

    def save(self, name, command, **data):
        (self.root / f"{name}.json").write_text(json.dumps(
            dict(command=command, structured=True, messages=[], data=data)))

    def test_signed_internal_energy_is_preserved_and_reconciled(self):
        folder = self.root / "cells0"
        cells = folder / "cells.csv"
        header = cells.read_text().splitlines()[0]
        rows = "0,a,1,0.5,-0.25,1\n0,b,1,0.5,1.25,1\n"
        cells.write_text(header + "\n" + rows)
        area = dict(cell_count=2, total_area_um2=2)
        power = dict(leakage_w=1, internal_w=1, switching_w=3, total_w=5)
        result = probe.cell_costs(folder, area, power)
        self.assertEqual(result["by_origin"][0]["internal_power_w"], -0.25)
        for bad in ("nan", "-inf", "-0.5"):
            cells.write_text(header + "\n" + rows.replace("-0.25", bad))
            with self.assertRaises(ValueError):
                probe.cell_costs(folder, area, power)
        for bad in ("0,a,1,-0.5,-0.25,1", "0,a,1,0.5,-0.25,-1"):
            cells.write_text(header + "\n" + bad + "\n")
            with self.assertRaises(ValueError):
                probe.group_cells(folder, ["static_power_w", "internal_power_w", "switching_power_w"])

    def collect(self):
        return probe.collect(self.root, self.traces, "tb/dut", "power")

    def test_workloads_and_unowned_cost_are_separate(self):
        data = self.collect()
        self.assertEqual(data["mean_total_w"], 5.5)
        self.assertEqual(data["mean_leakage_w"], 1.5)
        self.assertIsNone(data["workloads"]["idle"]["by_origin"][0]["rtl_origin"])
        self.assertEqual(data["workloads"]["idle"]["unowned_switching"]["clock_w"], 1)

    def test_summary_uses_design_costs_and_keeps_the_full_score(self):
        replay = dict(topology="auto", **self.collect())
        score = dict(status="eligible", objective="power", track="rtl", init="unknown",
                     metric="mean_total_w", saving=0.0, baseline=replay, candidate=replay)
        brief = probe.summary(score)
        self.assertEqual(brief["candidate"]["mean_total_w"], 5.5)
        self.assertEqual(brief["baseline"]["workloads"]["busy"], {"total_w": 6, "leakage_w": 2})
        self.assertNotIn("by_origin", json.dumps(brief))
        self.assertIn("by_origin", score["candidate"]["workloads"]["busy"])
        area = dict(topology="auto", area_um2=2, by_origin=[])
        self.assertEqual(probe.summary(dict(score, objective="area", metric="area_um2",
                                            baseline=area, candidate=area))["candidate"],
                         {"topology": "auto", "area_um2": 2})

    def test_degraded_timing_and_uninitialized_state(self):
        (self.root / "timing.status").write_text("degraded")
        with self.assertRaisesRegex(ValueError, "incomplete timing"):
            self.collect()
        flow = probe.flow(Namespace(top="dut", liberty=["a"], gold="g", sdc="s", timeout=5, init="unknown"),
                          "r", "auto", [])
        self.assertEqual(flow.count("check_equivalence -init unknown"), 2)
        self.assertIn("report_timing_status -quiet", flow)

    def test_reject_invalid_reports(self):
        cases = [
            ("rtl", "verdict", "UNKNOWN"), ("mapped", "verdict", "DIFFERENT"),
            ("timing", "clean", False), ("qor", "hold.wns_ns", -0.01),
            ("qor", "drv.max_fanout", 1), ("qor", "unresolved_clock_endpoints", 1),
            ("qor", "mpw_violations", 1), ("qor", "min_period_violations", 2),
            ("area", "total_area_um2", 3), ("power1", "activity.path", "idle.vcd"),
            ("power0", "activity.vcd_coverage.rtl.primary_inputs_matched", 0),
            ("power0", "activity.vcd_coverage.signals_resolved", 0),
            ("power0", "activity.vcd_coverage", None), ("power0", "dynamic_w", None),
            ("power0", "leakage_w", float("nan")), ("power0", "leakage_cells.with_data", 0),
            ("power0", "switching_w", 4), ("power1", "total_w", 0),
        ]
        for stage, field, value in cases:
            with self.subTest(stage=stage, field=field):
                path = self.root / (stage + ".json")
                original = path.read_text()
                obj = json.loads(original)
                parent = obj["data"]
                *keys, last = field.split(".")
                for key in keys:
                    parent = parent[key]
                parent[last] = value
                path.write_text(json.dumps(obj))
                with self.assertRaises(ValueError):
                    self.collect()
                path.write_text(original)

    def test_reject_unvalidated_gate_and_missing_price(self):
        folder = self.root / "cells0"
        (folder / "lib_cells.csv").write_text("lib_cell_id,clock_gating_cell\n0,latch_posedge\n")
        with self.assertRaisesRegex(ValueError, "gated clock"):
            self.collect()
        (folder / "cells.csv").write_text("lib_cell_id,rtl_origin,area_um2\n0,,0\n")
        with self.assertRaisesRegex(ValueError, "positive area"):
            probe.cell_costs(folder, {"cell_count": 1, "total_area_um2": 1})

    def test_leakage_survives_an_unmodeled_internal_component(self):
        cells = self.root / "cells0/cells.csv"
        cells.write_text(cells.read_text().replace("0,,2,1,1,2", "0,,2,1,,2"))
        with self.assertRaisesRegex(ValueError, "missing internal_power_w"):
            self.collect()
        result = probe.collect(self.root, self.traces, "tb/dut", "leakage")
        self.assertEqual(result["mean_leakage_w"], 1.5)
        self.assertNotIn("mean_total_w", result)
        brief = probe.summary(dict(status="eligible", objective="leakage", track="rtl", init="unknown",
                                   metric="mean_leakage_w", saving=0, baseline=result, candidate=result))
        self.assertEqual(brief["candidate"]["workloads"]["idle"], {"leakage_w": 1})
        cells.write_text("lib_cell_id,rtl_origin,area_um2,static_power_w\n0,,2,0\n")
        with self.assertRaisesRegex(ValueError, "attributed"):
            self.collect()

    def test_inconsistent_dynamic_or_missing_match_counts(self):
        path = self.root / "power0.json"
        report = json.loads(path.read_text())
        report["data"].update(dynamic_w=400, total_w=401)
        path.write_text(json.dumps(report))
        with self.assertRaisesRegex(ValueError, "dynamic"):
            self.collect()
        rtl = report["data"]["activity"]["vcd_coverage"]["rtl"]
        rtl.update(registers=None, registers_matched=None)
        path.write_text(json.dumps(report))
        with self.assertRaisesRegex(ValueError, "VCD counts"):
            self.collect()

    def test_relative_sdc_source_is_resolved_from_the_project(self):
        project = self.root / "project"
        (project / "constraints").mkdir(parents=True)
        sdc = project / "constraints/top.sdc"
        sdc.write_text("source constraints/io.sdc\n")
        (project / "constraints/io.sdc").write_text("set_load 2 [all_outputs]\n")
        args = Namespace(top="dut", scope="dut", liberty=["a"], gold="g", sdc=sdc,
                         timeout=5, init="unknown", objective="power", boson="tool",
                         out=Path(r"replay {1} \results"))
        args_path = project / args.out
        args_path.mkdir()
        original = Path.cwd()
        self.addCleanup(os.chdir, original)
        os.chdir(project)

        def check_paths(command, **kwargs):
            cwd = Path(kwargs.get("cwd", Path.cwd()))
            included = sdc.read_text().split()[1]
            self.assertEqual((cwd / included).read_text(), "set_load 2 [all_outputs]\n")
            folder = args_path / "baseline"
            self.assertEqual(Path(command[-1]), folder / "flow.tcl")
            text = Path(command[-1]).read_text()
            for item in ("rtl.json", "constraints.sdc", "qor.json", "power0.json", "cells1"):
                self.assertIn(f"[file join [file dirname [info script]] {item}]", text)

        with patch.object(probe.subprocess, "run", side_effect=check_paths), \
                patch.object(probe, "collect", return_value={}):
            probe.replay(args, "baseline", "g", "auto", self.traces)

    def test_frozen_build_and_applied_constraints(self):
        binary = self.root / "tool"
        binary.write_text("original")
        source = self.root / "qor.json"
        args = Namespace(track="rtl", topology="auto", objective="area", workload=[],
                         boson=str(binary), gold=source, candidate=source, sdc=source,
                         liberty=[], out=self.root)

        for side in ("baseline", "candidate"):
            (self.root / side).mkdir()
            (self.root / side / "constraints.sdc").write_text("create_clock -period 1 clk\n")
        def mutate(*_):
            binary.write_text("changed")
            return {}
        with patch.object(probe, "replay", side_effect=mutate):
            with self.assertRaisesRegex(ValueError, "inputs changed"):
                probe.compare(args)
            (self.root / "baseline/constraints.sdc").write_text("set_max_delay 1\n")
            with self.assertRaisesRegex(ValueError, "constraints differ"):
                probe.compare(args)

    def test_repeated_libraries_preserve_order(self):
        args = probe.parse_args("--liberty a b --liberty c --top t --gold g --candidate r "
                                "--sdc s --out o --objective area --track rtl".split())
        self.assertEqual(args.liberty, [Path("a"), Path("b"), Path("c")])
        self.assertEqual(args.init, "unknown")

    def test_rtl_track_and_power_requirements(self):
        with self.assertRaisesRegex(ValueError, "fixes adder_topology"):
            probe.compare(Namespace(track="rtl", topology="ripple"))
        with self.assertRaisesRegex(ValueError, "traces"):
            probe.compare(Namespace(track="joint", objective="leakage", workload=[]))
        with self.assertRaisesRegex(ValueError, "unique"):
            probe.compare(Namespace(track="joint", objective="power", workload=[("idle", "a", "b")]*2))
        with self.assertRaisesRegex(ValueError, "unsafe"):
            probe.word("top} [exit] {")


if __name__ == "__main__":
    unittest.main()
