import json
import sys
import tempfile
import unittest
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
        self.save("timing", "check_timing", checked=True, clean=True)
        self.save("qor", "report_qor", endpoints=1, has_timing_data=True,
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

    def collect(self):
        return probe.collect(self.root, self.traces, "tb/dut")

    def test_workloads_and_unowned_cost_are_separate(self):
        data = self.collect()
        self.assertEqual(data["mean_total_w"], 5.5)
        self.assertEqual(data["mean_leakage_w"], 1.5)
        self.assertIsNone(data["workloads"]["idle"]["by_origin"][0]["rtl_origin"])
        self.assertEqual(data["workloads"]["idle"]["unowned_switching"]["clock_w"], 1)

    def test_reject_invalid_reports(self):
        cases = [
            ("rtl", "verdict", "UNKNOWN"), ("mapped", "verdict", "DIFFERENT"),
            ("timing", "clean", False), ("qor", "hold.wns_ns", -0.01),
            ("qor", "drv.max_fanout", 1), ("qor", "unresolved_clock_endpoints", 1),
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
