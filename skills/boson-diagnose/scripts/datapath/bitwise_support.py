#!/usr/bin/env python3
"""Find unused inputs of small bitwise expressions in a Boson datapath snapshot."""
import argparse
from functools import lru_cache
from itertools import product
import json
from pathlib import Path
import re


WIRES = {"WIRE", "WIRE_PINNED"}
OPS = {name + suffix: name for name in ("AND", "OR", "NOT", "XOR", "XNOR")
       for suffix in ("_U", "_S")}


def load_snapshot(path):
    text = path.read_text().strip()
    if text.startswith("boson_snapshot"):
        match = re.fullmatch(r"boson_snapshot\(\s*\d+\s*,\s*(.*)\);", text, re.DOTALL)
        if not match:
            raise ValueError("invalid boson_snapshot wrapper")
        text = match.group(1)
    return json.loads(text)


@lru_cache(maxsize=8192)
def unused_inputs(expr, count):
    # At the input of every supported bitwise gate Z is sampled as X.
    # Truth order 0 < X < 1 gives AND=min, OR=max and NOT=reverse.
    def evaluate(node, row):
        if isinstance(node, int):
            return row[node]
        op, *children = node
        a = evaluate(children[0], row)
        if op == "NOT":
            return 2 - a
        b = evaluate(children[1], row)
        if op == "AND":
            return min(a, b)
        if op == "OR":
            return max(a, b)
        if a == 1 or b == 1:
            return 1
        return 2 * ((a != b) == (op == "XOR"))

    table = {row: evaluate(expr, row) for row in product(range(3), repeat=count)}
    return tuple(i for i in range(count) if all(
        result == table[row[:i] + (0,) + row[i + 1:]] for row, result in table.items()))


def bitwise_graph(graph):
    if graph["level"] != "datapath_compiler":
        raise ValueError("expected a datapath_compiler stage")
    nodes, edges = graph["nodes"], graph["edges"]
    widths = nodes["width"]
    kinds = [graph["kinds"][k]["name"] for k in nodes["kind"]]
    if len(kinds) != len(widths):
        raise ValueError("inconsistent node columns")
    pins = {}
    for dst, pin, src, inv in zip(*(edges[k] for k in ("dst", "pin", "src", "inv")), strict=True):
        if not (0 <= src < len(kinds) and 0 <= dst < len(kinds)):
            raise ValueError("edge outside snapshot")
        if kinds[dst] in WIRES or kinds[dst] in OPS:
            if (dst, pin) in pins:
                raise ValueError(f"duplicate pin {pin} on node {dst}")
            pins[dst, pin] = src, inv

    def base(node):
        seen = set()
        while kinds[node] in WIRES and (node, 0) in pins:
            if node in seen:
                raise ValueError(f"wire cycle at node {node}")
            seen.add(node)
            src, inv = pins[node, 0]
            if inv or widths[src] != widths[node]:
                break
            node = src
        return node

    gates = {}
    for node, kind in enumerate(kinds):
        if kind in OPS:
            op = OPS[kind]
            inputs = [pins[node, p] for p in range(1 if op == "NOT" else 2)]
            if all(not inv and widths[src] == widths[node] for src, inv in inputs):
                gates[node] = op, tuple(base(src) for src, _ in inputs)
    return gates, widths


def analyze(graph):
    gates, widths = bitwise_graph(graph)
    examined = 0
    hits = []
    for root in gates:
        pending = [frozenset([root])]
        seen = set()
        while pending:
            cut = pending.pop()
            if cut in seen:
                continue
            seen.add(cut)
            boundary = {v for gate in cut for v in gates[gate][1]} - cut
            if len(cut) < 4:
                pending.extend(cut | {v} for v in sorted(boundary) if v in gates)
            if not 2 <= len(boundary) <= 4:
                continue
            leaves = sorted(boundary)

            def expression(node, ancestors):
                if node in ancestors:
                    raise ValueError(f"combinational cycle at node {node}")
                if node in boundary:
                    return leaves.index(node)
                op, args = gates[node]
                return (op, *(expression(v, ancestors | {node}) for v in args))

            expr = expression(root, set())
            examined += 1
            unused = unused_inputs(expr, len(leaves))
            if unused:
                hits.append(dict(root=root, width=widths[root], gates=sorted(cut),
                                 leaves=leaves, expression=expr, unused=[leaves[i] for i in unused]))
    return dict(design=graph["design"], stage=graph["stage"], cuts_examined=examined,
                roots_with_unused_inputs=len({hit["root"] for hit in hits}), witnesses=hits)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="stage .js file or its JSON graph payload")
    args = parser.parse_args()
    try:
        report = analyze(load_snapshot(args.snapshot))
    except (OSError, KeyError, ValueError, IndexError, TypeError) as exc:
        parser.exit(2, f"{args.snapshot}: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
