# Writing efficient Boson scripts, SDCs and RTL

Be on the lookout for inefficiencies whenever you read, write, or debug a user's
Tcl scripts, SDCs, or RTL. Catching a slow Tcl loop, an unrolled SDC, a cold
library reload, or a serial RTL idiom early often saves far more wall time — or
more slack — than tuning synthesis knobs. Flag the inefficiency explicitly and
offer a concrete rewrite.

## 1. Netlist summaries and cell census: use native reports, never Tcl loops

**Anti-pattern:** walking every cell in the design with `foreach_in_collection`
and calling `get_attribute` per cell to count mapped cells, sum area, count
flops, or tally `ref_name`:

```tcl
# SLOW: millions of Tcl/attribute calls on a large design (can take longer than compile)
set mapped 0
set area 0.0
foreach_in_collection c [get_cells -hierarchical *] {
    if {[get_attribute $c is_hierarchical]} { continue }
    set a [get_attribute $c area]
    if {$a > 0} { incr mapped; set area [expr {$area + $a}] }
}
```

**Rewrite:** use Boson's native bulk reports, which walk the internal design
database in one pass in milliseconds to seconds:

```tcl
report_area -summary          ;# live cell count, sequential count, total cell area (um^2), avg fanout
report_area                   ;# same + per-library-cell histogram
report_synth                  ;# same composition summary under synthesis header
report_qor                    ;# setup/hold WNS/TNS/violators + live cell count + cell area by kind
report_gates                  ;# per-lib-cell census: instances, total area, library (most-used first)
report_reference              ;# per-lib-cell census: library, unit area, count, total area, b/m/n flags
report_usage                  ;# total cell/macro counts and area vs floorplan core utilization
```

- For a count of a filtered subset, use `sizeof_collection [get_cells ...]` or
  `filter_collection` rather than counting in a Tcl loop.
- On isolated sub-block compiles, a wrapper containing only black-boxed
  sub-blocks or an adapter whose outputs are constant/unobservable legitimately
  maps to zero standard cells (`report_area` / `report_gates` reports 0 mapped
  cells / 0 area). Treat that as a zero-logic root and inspect
  `report_register_merges` / compile warnings rather than treating zero mapped
  cells as a Boson failure.

## 2. Library loading, caches, and persistent sessions

- **One `read_liberty` call per corner, never a loop (`LIB-122`).** Passing one
  file per call parses and merges serially; passing the whole list parses in
  parallel batches (minutes → seconds on multi-hundred-file PDKs):

  ```tcl
  # SLOW (serial; triggers LIB-122)
  foreach lib $libs { read_liberty $lib }

  # FAST (parallel batches)
  read_liberty {*}$libs
  ```

- **Keep caches persistent across runs.** Set `libcache_dir` (`help lib_cache`)
  and keep `$XDG_CACHE_HOME` (default `~/.cache/boson`) on persistent local
  storage. Ephemeral containers with an empty home directory rebuild the Liberty
  cache and arithmetic structure timing on every run.
- **Keep one session for multi-design or RTL-iteration loops (`SYS-121`,
  `help design_loop`).** Launching a fresh `boson` process per candidate or
  sub-block pays library reading, GPU startup, and structure characterization
  every time. When library reads take a third or more of wall time, Boson prints
  `SYS-121` at exit — switch to one session (`boson --control <dir>` +
  `boson steer`, or a Tcl loop):
  - Same block, static SDC: read libraries and SDC once; each `compile` replaces
    only the design.
  - Different blocks, or an SDC that inspects design objects
    (`sizeof_collection`, `foreach_in_collection`, `get_object_name`): call
    `reset_design` before each `compile -sdc` (and re-apply design-scoped
    settings like `set_dont_use`).

## 3. SDCs and object queries: batch, scope, and avoid redundant scans

- **Replace thousands of unrolled per-object SDC lines with a batched command or
  a clean bulk `foreach_in_collection`.** Emitting thousands of separate
  `set_load`, `set_input_delay`, `set_false_path`, `set_disable_timing`, or
  `set_timing_derate` lines pays Tcl parsing, lookup, and staging overhead on
  every line:

  ```tcl
  # SLOW: thousands of unrolled per-object lines
  set_load 0.05 [get_ports out[0]]
  set_load 0.05 [get_ports out[1]]
  ...

  # FAST (preferred): one command with a collection or glob pattern
  set_load 0.05 [get_ports out[*]]

  # FAST (when applying a command per member of a collection):
  # Boson stages a clean constraint-only body in one native bulk pass
  # (foreach_in_collection_bulk, on by default).
  foreach_in_collection p [get_ports out[*]] {
      set_load 0.05 $p
  }
  ```

  Keep `if` branches, string manipulation, and nested `get_*` re-lookups out of
  large `foreach_in_collection` bodies — those force Boson off the native bulk
  staging path and back into per-member Tcl evaluation.
- **Scope library-wide constraints (`set_timing_derate`, `set_dont_use`).** Do
  not emit one `set_timing_derate` command per library cell across tens of
  thousands of unused Liberty cells; scope derates to patterns or to the library
  cells the design/flow actually instantiates.
- **Avoid looping hundreds of full-hierarchy `-filter "full_name =~ ..."`
  scans.** Calling `get_cells -hierarchical -quiet -filter "full_name =~ $pat"`
  with `append_to_collection` and `sizeof_collection` inside a loop over a
  chip-wide pattern list scans the whole design repeatedly — especially costly
  when most patterns miss on a sub-block or when interleaved with pin queries.
  Prefer:
  - passing the glob directly as the positional pattern
    (`get_cells -hierarchical -quiet $pat` or one call with a pattern list),
  - narrowing the search to the relevant hierarchy prefix (`u_sub/*`), and
  - building the target collection once before guarding with `sizeof_collection`
    instead of checking inside every loop iteration.
- **Keep collection handles as collections.** Pass `$cells` / `$pins` directly
  to constraint and query commands (`set_false_path -from $regs`,
  `get_pins -of_objects $cells`). Do not convert collections to strings with
  `get_object_name` only to feed those names back into `get_cells` / `get_pins`.
- **Dry-run and guard SDCs.** Use `check_sdc <file>` to check constraints before
  a long compile, and pass `--strict` in automated loops so unmatched selectors
  fail immediately instead of silently dropping constraints.

## 4. RTL patterns optimal for Boson synthesis

- **Keep arithmetic behavioral (`+`, `-`, `*`, comparators).** Boson's datapath
  compiler automatically selects and times fast architectures (ripple,
  carry-select, Sklansky, Brent-Kung, Han-Carlson, Booth/Wallace) for the target
  clock and library. Hand-built gate-level adder, multiplier, or compressor
  trees usually cost area and timing unless a critical-path datapath audit
  proves otherwise.
- **Eliminate serial-dependency coding idioms that hide parallelism:**
  - *Per-step carry folding* (`s = s + w; s = s[W-1:0] + s[W];` in a loop) →
    accumulate one wide sum and fold once or twice at the end.
  - *Serial reduction loop* (`acc = acc OP x[i]`) → write a balanced reduction
    tree.
  - *`found`-flag first-match scan* or *encode-then-decode* (`1 << idx`) →
    last-assignment-wins / balanced priority tree, or drive decode directly from
    the one-hot first bit (`c & ~(c - 1)`).
  - *Long overlapping `if / else if` chains* → parallel `case` or one-hot select
    (only when mutual exclusivity is proven); use late-select / Shannon
    expansion for a late-arriving select signal.
  - *Separate compare-then-subtract / saturate* (`a >= b ? a - b : ...`) →
    compute `a - b` once and reuse its borrow/sign bit.
  - *High-fanout broadcast register* feeding many consumers → duplicate the
    register per consumer group, or precompute/register decoded control signals
    one cycle early.
- **Feed behavioral SystemVerilog/Verilog directly to `compile`.** Avoid
  pre-elaborating through an external tool that writes partially lowered
  structural Verilog containing unmapped internal cells (for example `$bwmux` or
  other `$*` primitives) unless fully techmapped to the target Liberty library.
  Use `read_verilog` only for already-mapped structural gate netlists.
