import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "datapath"))
from bitwise_support import analyze, load_snapshot, unused_inputs


def example():
    # a | ((wire(a) & b) | c)
    ops = ["PORT_IN", "PORT_IN", "PORT_IN", "WIRE", "AND_S", "OR_U", "OR_S"]
    return {"level": "datapath_compiler", "design": "mixed", "stage": "sweep_unreachable",
            "nodes": {"kind": list(range(7)), "width": [9] * 7},
            "kinds": [{"name": op} for op in ops],
            "edges": {"dst": [3, 4, 4, 5, 5, 6, 6], "pin": [0, 0, 1, 0, 1, 0, 1],
                      "src": [0, 3, 1, 4, 2, 0, 5], "inv": [0] * 7}}


class BitwiseSupportTests(unittest.TestCase):
    def test_regrouped_absorption(self):
        hits = analyze(example())["witnesses"]
        self.assertEqual([(h["root"], h["unused"], h["gates"]) for h in hits],
                         [(6, [1], [4, 5, 6])])

    def test_pinned_wire_alias(self):
        g = example()
        g["kinds"][3]["name"] = "WIRE_PINNED"
        self.assertEqual(analyze(g)["witnesses"], analyze(example())["witnesses"])

    def test_boundaries(self):
        for change in ("width", "inverted", "opaque"):
            g = example()
            if change == "width":
                g["nodes"]["width"][3] = 1
            elif change == "inverted":
                g["edges"]["inv"][0] = 1
            else:
                g["kinds"][3]["name"] = "DFF"
            self.assertEqual(analyze(g)["witnesses"], [])

    def test_unknown_survives_boolean_cancellation(self):
        for op in ("XOR", "XNOR"):
            self.assertEqual(unused_inputs(("OR", 0, (op, 1, 1)), 2), ())
        self.assertEqual(unused_inputs(("AND", 0, ("OR", 0, ("NOT", 1))), 2), (1,))

    def test_snapshot_wrapper(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stage.js"
            path.write_text("boson_snapshot(17," + json.dumps(example()) + ");\n")
            self.assertEqual(load_snapshot(path), example())
