# Two-tier session + Parquet loop for large chips

On 1M–5M cell designs, dumping full-chip tables or unbounded path sets on every
RTL iteration burns gigabytes of disk and floods context windows. Use a two-tier
loop instead: cheap, bounded exports on every candidate, plus `save_session`
checkpoints for on-demand deep dives without recompiling RTL.

## Tier 1 — Per-candidate cheap artifacts

Compile with `-provenance` (does not change the netlist) and collect three small
artifacts per candidate:

```tcl
compile ... -provenance
update_timing
if {[report_timing_status -quiet] ne "complete"} { error "Timing did not complete" }

# 1. Compact QoR scoreboard (WNS, TNS, violating endpoints, cell/area mix)
report_qor -summary > iter_${N}/qor.rpt

# 2. Structured critical paths + shared choke points
report_timing -format json -group_by_bus -max_paths 10 -file iter_${N}/timing.json
report_bottleneck -by rtl_line -max 15 -format json -file iter_${N}/bottleneck.json

# 3. Bounded design tables (default: 200 worst setup paths, 50 MB safety guard)
write_design_tables iter_${N}/tables -tables {paths path_points clocks}
```

- On smaller blocks (<= ~100k cells), bare `write_design_tables iter_${N}/tables`
  writes all 10 tables in Parquet under the 50 MB safety guard.
- On 1M–5M cell chips, narrow to `-tables {paths path_points clocks}` per
  iteration (~0.2 MB for 200 setup paths). `path_points` carries both `cell_id`
  and `rtl_origin` directly, so path-level provenance analysis does not require
  exporting the multi-million-row `pins` table.
- Keep `save_session` checkpoints only for **baseline** and **current best**
  (overwrite `best.bsn` when a candidate beats best):

```tcl
save_session checkpoints/best.bsn
```

`save_session` persists `compile -provenance` records (elaborated origins,
datapath blocks, and post-map cell edit history) inside the design snapshot, so
reloading a checkpoint preserves `report_provenance` and provenance-enriched
`write_design_tables` without recompiling RTL. Check `help write_design_tables`
and `help report_bottleneck` on older Boson builds to confirm flag support.

## Comparing two runs (`diff_tables.py`)

Compare any two `write_design_tables` directories (baseline vs. candidate, or
best vs. candidate) with `scripts/diff_tables.py`:

```sh
python3 skills/boson-rtl-optimize/scripts/diff_tables.py \
    iter_0/tables iter_4/tables --top 15
```

- Reads Parquet automatically when `pyarrow` or `duckdb` is installed, or reads
  `-format csv` directories with zero external dependencies (pure Python stdlib).
- Reports:
  1. **Summary delta**: WNS, TNS, violating path count, exported path count, and
     (when `cells` is exported) total cell count and area (`um^2`).
  2. **Endpoint shifts**: worst regressions, top improvements, new endpoints, and
     resolved endpoints (`delta_ns = cand_slack - base_slack`).
  3. **Provenance attribution**: WNS / violating-path shifts grouped by
     `rtl_origin` (`file:line`) from `path_points`, plus cell-count and area
     shifts grouped by `rtl_origin` and `rtl_instance` (module hierarchy) when
     `cells` is present.
- Pass `--json` for machine-readable output, `--check setup|hold|all` (default
  `setup` so setup and hold slacks are not mixed), and `--top N` to control how
  many rows each section prints.

## Tier 2 — On-demand deep dive from a saved session

When a candidate shows an unexpected area jump, a buffering surge, or a wide
bus-family regression that the top 200 paths do not explain, reload the
checkpoint and export deeper tables on demand:

```tcl
load_session checkpoints/best.bsn

# Deep path + structure export (joins path_points.cell_id -> cells.cell_id
# without paying for the full pins table; -force overrides the 50 MB guard)
write_design_tables deep/best \
    -tables {cells nets paths path_points} \
    -max_paths 2000 \
    -force

# Full RTL-to-gate provenance story survives load_session directly
report_provenance [get_timing_paths -max_paths 5] > deep/best/prov_top5.rpt
```

- After `load_session`, `write_design_tables` automatically restores live timing
  when `arcs`, `paths`, or `path_points` are requested (`pins`-only exports use
  the restored pin timing directly).
- Use `-delay_type min` or `-delay_type min_max` when diagnosing hold
  violations, and `-slack_lesser_than 0` with `-all_paths` when you want every
  violating endpoint on a tight block.
- Compare the deep exports with the same script (`diff_tables.py deep/base
  deep/cand`) to see per-`rtl_origin` and per-`rtl_instance` area, buffer/cell
  count, and slack shifts side by side.

## Driving a warm session from Python (`boson_client.py`)

Python-driven optimization loops and agents can speak directly to boson's
`control.sock` JSON protocol v2 over a local Unix socket with zero external
dependencies using `scripts/boson_client.py`. From the repository root, run
`export PYTHONPATH="$PWD/skills/boson-rtl-optimize/scripts:$PYTHONPATH"`.
Managed sessions verify the daemon PID with Linux Unix socket credentials.

```python
from pathlib import Path
from boson_client import BosonSession

libs = sorted(Path("/path/to/libs").glob("*.lib.gz"))
with BosonSession(boson_bin="boson", control_dir="./loop", libs=libs, extra_args=["--strict"]) as b:
    b.exec_file("setup.tcl")
    b.exec("reset_design; compile rtl/v1.sv -top top -sdc top.sdc -provenance")
    b.exec('update_timing; if {[report_timing_status -quiet] ne "complete"} { error "Timing did not complete" }')
    wns = b.call("report_wns")
    qor = b.call("report_qor", "-summary")
    print(wns, qor)
```

- Automatically launches `boson --control <dir> --keep-alive`, waits for
  `hello`, loads `libs` once, and cleanly stops the daemon on exit (even on
  exception). Place `log_file` outside the control directory.
- `b.call(cmd, *args)` passes arguments as-is (no Tcl quoting) and returns the
  parsed `as_json` envelope; pass `fmt="text"` for plain Tcl text.
- `b.exec(tcl)` / `b.exec_file(path)` execute arbitrary Tcl and automatically
  resolve spilled `results/<id>.json` records when output exceeds the socket
  clip limit.
- `exec_file` uses Tcl `source -encoding utf-8` with an absolute path so sibling imports using
  `[info script]` work. The daemon must have access to the file.
- Pass `attach=True` to connect to an already-running `boson --control <dir>`
  without spawning or stopping it.
