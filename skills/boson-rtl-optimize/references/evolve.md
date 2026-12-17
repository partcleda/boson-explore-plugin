# Evolutionary RTL optimisation with boson

You rewrite the RTL; boson scores each rewrite. You keep the best one and
iterate within a fixed budget. Every candidate must be **provably the same
design** at its ports before it gets a score. A faster design that computes
something different is not a result.

## Choose the evaluator

Run `boson rtl-loop --help` and read `init --help` and `try --help` under
that subcommand. Use the [native workspace](rtl-loop.md) when it supports
the requested scoring policy, proof assumptions and frozen flow. Follow
the setup, equivalence and anti-gaming rules below on either path.

Use [the manual loop](#the-manual-loop) when the installed CLI lacks
`rtl-loop` or the objective needs a custom flow, such as per-candidate
VCD replay or physical implementation. If the native workflow encounters
a failed proof, a constraint error or a missing runtime dependency,
diagnose it. Never switch evaluators to admit a rejected edit. Keep any
separate experiment within the original budget.

## Set up before the first edit

- **Objective**, pick one: max Fmax, min area, min workload power, or min leakage. Optionally add
  caps on the others (e.g. maximise Fmax with area ≤ baseline + 15 %).
  - In the manual flow, estimate single-clock Fmax in GHz as 1 / (T − WNS)
    with both times in ns. Label the method. Native Fmax uses
    `measure_fmax`. Check the limiting clock before comparing.
  - Declare tie-breaking up front. Use a secondary metric within ~0.5 %
    for manual search or the declared policy order for native search.
- **Budget** a fixed number of attempts and a wall-clock cap. Native
  search charges submitted child trials including failures. Manual
  search counts scored evaluations. Include verification time in planning.
- **Freeze** the SDC, the clock, the Liberty set and the flow script.
  Record their hashes. For cost objectives choose a baseline meeting
  setup, hold and design rules. Freeze the workload and initial-state
  assumption. Use separate budgets for RTL-only and joint tuning.
- **For the manual Fmax estimate**, choose a clock the baseline misses by
  tens of percent when permitted. Repair stops once timing is met, so at
  a loose clock good candidates can saturate at 1/T. Keep the user's
  target for final confirmation.
- Work on a git branch with a clean tree. Score the unmodified RTL first
  (iteration 0) and score it twice: the two results should be identical.

## Never change the function

- Keep the same ports, the same latency, the same reset behaviour, and the
  same value on every output in every cycle from reset. That includes
  intermediate values that are observable, and the results the original
  gives for illegal or unused encodings. Retiming and re-encoding internal
  state are fine. Anything visible at the ports is not.
- **Every candidate passes the equivalence gate before it is scored**:
  1. **Lint.** Reject multiply-driven nets: two continuous drivers, or a
     continuous plus a procedural driver (Verilator `MULTIDRIVEN` as an
     error, or Yosys `check -assert` after `proc`). Reject
     use-before-declare (don't pass any "allow use before declare"
     option). Also reject preprocessor directives, synthesis pragmas, new
     X literals or `unique`/`priority` qualifiers, `initial`, `#` delays,
     and system tasks. The same text must mean the same hardware in
     simulation, formal and synthesis.
  2. **Formal sequential equivalence** against the original, with
     boson's own LEC, `check_equivalence`. It builds the miter itself,
     compares every output in every cycle from reset with all inputs free,
     and proves it (signal correspondence, BMC and k-induction):
     ```
     check_equivalence -gold {orig/a.sv orig/b.sv} -gate {cand/a.sv cand/b.sv} \
         -top my_top -I {include dirs} -D {DEFINES} -G {PARAM=value}
     ```
     In manual mode, run it in the same session that scores the candidate.
     Native trials run their own proof before scoring. Check that the
     installed defaults match the design's initial-state contract. `-init`
     sets the starting register state (`zero` or `unknown`): match how the
     design is reset. `-blackbox {mod ...}` cuts large submodules both
     copies share unchanged, which keeps the proof small on big blocks;
     prove a changed submodule on its own with `-top`. `-timeout <s>` bounds
     a gate run; in scripts, `-quiet` returns 1, 0 or -1. Read the verdict
     honestly: `EQUIVALENT` is a proof; `NOT_EQUIVALENT` comes with a
     counterexample trace (inputs per cycle), so read it and fix or reject
     the candidate; `UNKNOWN` is neither, so it is not a pass: retry with a
     larger `-max_k` or reject. `help check_equivalence` lists every option.
     Only if boson's LEC cannot be used, fall back to a hand-built miter in
     another tool, and keep it sound: don't ignore X on the gold side
     (`-ignore_gold_x`) and then zero undefined values, which turns the
     X-mask into `gold == 0` and hides every 0→1 difference; if you zero
     undefined values (`setundef -zero`), do it on both copies. Report
     PROVEN or BOUNDED(k) honestly: BOUNDED only means no difference was
     found within k cycles.
  3. **Lockstep co-simulation** against the original, comparing every
     output bit at every clock edge. Pulse every reset at time 0 and again
     mid-run. Random seeds aren't enough: add **directed configuration
     corners**, i.e. every mode, divider, clock ratio, format or CSR
     setting the block supports, plus back-pressure and error paths. Some
     non-equivalent candidates pass random stimulus and fail only on a
     corner.
- Test the gate itself first. It must PASS the original and FAIL a few
  hand-made mutants, including a 0→1 output flip.

## Anti-gaming

- Don't touch the SDC, the clock, I/O delays, case analysis, or the flow
  script. In the RTL track only RTL edits count. In the joint track also
  record the selected adder topology.
- Don't remove reachable logic. Remove a mode only when it is provably
  unreachable, for example because a configuration input is tied in the
  SDC or a parameter fixes it, and let formal confirm that.
- Never write RTL that detects the testbench or behaves differently off
  the tested paths.
- **Check that a gain is real, not a timing-model artifact.** If candidates
  bunch up just under 1/T, the period is saturating. Re-score the top
  candidates at a tighter clock: a separate diagnostic run that uses the
  same clock for all of them. Confirm a win of only a few percent with a
  rerun, or with a provably equivalent re-phrasing of the same RTL. The
  surface form of the RTL alone can move results by a few percent.

## The manual loop

Use this section and [Running boson](#running-boson) for the fallback
evaluator. Native searches follow [the workspace steps](rtl-loop.md)
instead. Both paths use the [reporting format](#reporting-back).

1. **Find the limiting logic.** For area, power or leakage, start with
   [the cost breakdown](#find-expensive-logic-before-editing). Keep timing
   as a constraint. For Fmax, read the critical path first. Prefer Boson's native
   `report_timing -format json -group_by_bus` and `report_bottleneck -by rtl_line`
   from the last candidate run, and `-format rtl` for a readable summary.
   Inspect `start_rtl`, `end_rtl`, `points[].rtl`, and per-path delay breakdowns
   to choose a hypothesis. For multi-iteration comparison and large-block
   checkpoints, save bounded `write_design_tables` exports (default 200 setup
   paths) + baseline/best `save_session` checkpoints and compare runs with
   `scripts/diff_tables.py` — see
   [session-parquet-loop.md](session-parquet-loop.md). Before the first
   evaluation, read the [native timing traceback guide](rtl-traceback.md)
   for availability checks, match kinds and missing-data handling.
2. **One hypothesis per candidate.** Make one change (or one small
   coherent set) that targets that logic. Run the free gate if the change
   is not trivial.
3. **Commit, gate, then score.** Every candidate is a commit, including
   failures and reverts. Never rewrite history.
4. **Log a ledger row** for each candidate, for example in `results.csv`:
   iteration, sha, gate verdict (lint / formal / sim), Fmax, WNS, area,
   power, Δ vs best, Δ vs baseline, and a one-line note. The note says
   which path you targeted and whether it moved.
5. **Keep or revert.** If the candidate didn't help, restore the best RTL
   (`git checkout <best_sha> -- rtl/`) before you try the next idea.
6. **Respect the budget.** Use all of it: when ideas run out, re-read the
   paths, combine partial wins, or trade unused area for speed. When a
   path will not move, or the block is slow to score, iterate on a minimal
   repro of the path or on its submodule alone, then bring the winner back
   as one candidate ([work-locally.md](work-locally.md)).
7. **Declare the final as an explicit commit** (`final: <sha>`). Rerun the
   flow on it and confirm the numbers reproduce. Then sign it off with a
   much longer run than the in-loop gate: `check_equivalence` of the final
   against the original RTL with a generous `-timeout` and `-max_k`, plus
   long random and directed simulation. Report the verdict as is.

## What tends to pay off with boson as the evaluator

- **Algorithmic and architectural rewrites** of the block on the critical
  path. Local gate tweaks pay off much less.
- **Retiming**: move an existing register forward or back across logic.
  Keep the post-reset outputs identical.
- **Late select / Shannon expansion** on a late-arriving signal: compute
  both outcomes in parallel and let the late signal pick at the end.
- **One-hot encodings** of states and selects. Flatten priority chains
  into parallel sum-of-products.
- **Precompute into flops**: register a decode, a compare or a next value
  one cycle early, from operands that are already registered.
- **Remove unreachable modes** (see Anti-gaming).
- **Keep arithmetic behavioural.** boson already builds fast adders and
  multipliers from `+` and `*`. Hand-built adder, compressor and Booth
  trees usually cost area and buy nothing. Hand-build one only when the
  critical path proves it's needed. If you do, and want it kept as
  written, mark it with `(* keep_hierarchy *)` / `(* dont_touch *)`, or
  `set_dont_touch <module or instance>` before `compile`. Check that
  `help set_dont_touch` mentions RTL hierarchy, because older boson
  releases ignore these. Allow those attributes explicitly in your lint.
- **Avoid serial-dependency idioms.** Fold wide accumulations once at the end
  instead of per loop step, write balanced reduction trees instead of serial
  `acc = acc OP x[i]` loops, drive one-hot decode directly (`c & ~(c - 1)`)
  instead of encode-then-decode (`1 << idx`), compute `a - b` once and reuse
  its borrow instead of separate compare-then-subtract, and feed behavioral
  RTL directly to `compile` rather than partially-lowered netlists. See
  [efficient-flows.md](../../boson-help/references/efficient-flows.md) for
  the full RTL, SDC and Tcl checklist.

## Running boson

Verify flags with `help <cmd>` in the boson shell, including
`help report_timing rtl` and `help report_timing json`.

### Keep one boson session for the whole loop

Reading the Liberty set, starting the GPU and timing the library's
arithmetic structures cost the same for every candidate. A boson process
per candidate pays them every time, and with a large Liberty set they are
most of a small block's run. Read the libraries and the SDC once, in one
session, and send that session each candidate: a `compile` without `-sdc`
replaces the previous design and keeps the libraries and the constraints.
A candidate compiled this way gets the same netlist and timing as in a
process of its own (`help design_loop` in the boson shell is the
reference; a release without that page still keeps the libraries and the
SDC this way).

Freeze `setup.tcl` with the other inputs. It names the libraries and
defines two procs, and runs no boson command itself: one proc reads what
the candidates share, the other scores a candidate:

```tcl
set LIBS {cells.lib macros.lib}
proc load_inputs {} {
    read_liberty {*}$::LIBS                    ;# all files in one call (parallel parse)
    read_sdc design.sdc
}
proc score {out args} {                        ;# args: the candidate's RTL files
    file mkdir $out
    compile {*}$args -top TOP -effort medium
    # repair_timing -setup                     ;# optional extra repair; freeze the choice
    update_timing
    if {[report_timing_status -quiet] ne "complete"} { error "Timing did not complete" }
    write_sdc $out/constraints.sdc             ;# what this candidate was timed under
    redirect $out/qor.rpt {report_qor}         ;# setup WNS / TNS -> Fmax
    redirect $out/timing.rtl.rpt {report_timing -format rtl -max_paths 10}
    report_timing -format json -max_paths 10 -file $out/timing.json
    redirect $out/area.rpt {report_area}       ;# total cell area
    # power objective: the candidate's own VCD; add -vcd_rtl if it names RTL signals
    redirect $out/power.rpt {report_power -vcd $out/sim.vcd}
    write_verilog $out/netlist.v
}
```

Start the session once, score every candidate through it, and stop it
when the loop ends:

```sh
boson --no-color --strict --control .boson-session > session.log 2>&1 &
session=$!
until boson steer .boson-session hello > /dev/null 2>&1; do
    kill -0 $session 2> /dev/null || { cat session.log; exit 1; }   # boson did not start
    sleep 1
done
boson steer .boson-session --timeout 3600 exec 'source setup.tcl; load_inputs' --wait
mkdir -p runs                                  # the shell opens runs/<sha>.json before boson runs
boson steer .boson-session --timeout 3600 exec 'score runs/<sha> rtl/a.sv rtl/b.sv' --wait > runs/<sha>.json
boson steer .boson-session exec exit
```

- `--control` needs a directory that does not exist yet, somewhere only
  you can create files (the working tree, not a shared `/tmp`): `boson
  steer` talks to whatever listens there. A session started with no
  script waits for requests and runs them in the order sent, one at a
  time.
- **Keep the reads inside `load_inputs`, and go on only when that request
  succeeded.** A read that fails inside a proc fails the request. A
  command that fails at the top level of a sourced file is only reported
  in the output: the rest of the file runs and the request still says
  `succeeded`, even when a library did not load.
- **`--strict` makes a bad constraint fail the compile.** Without it, a
  constraint boson cannot apply is skipped with a warning and every
  candidate is scored under the rest, in a session as in a script. Score
  iteration 0 in the `--strict` session first. If it fails on the SDC, the
  frozen SDC has constraints boson cannot apply: tell the user which. With
  their OK, freeze a copy of the SDC without exactly those constraints and
  name the copy in `setup.tcl`. Then stop the session, start a new
  `--strict` one (the old one still holds the original constraints) and
  score iteration 0 again. Record the copy's hash as the loop's SDC. Do not drop
  `--strict` instead: a later candidate that loses another constraint,
  for example by renaming a register an exception names, would then be
  scored without it and still enter the ranking.
- Do not pass `-sdc` to `compile` for a constraint file the session has
  already read. Current boson sources the file again and adds its
  constraints to the session's; older releases replace them.
- **An SDC that inspects objects as it runs** (`sizeof_collection`,
  `foreach_in_collection`, `get_object_name`) cannot be read before a
  design exists, and it has to run again for every candidate: a rewrite
  can change the objects it finds, and constraints kept from the baseline
  would miss them. Leave it out of `load_inputs`, make `score` start with
  `reset_design`, and pass `-sdc design.sdc` to every `compile`.
  `reset_design` keeps the libraries and clears the previous candidate's
  constraints, so this is the same in every release. It also clears
  design-scoped settings such as `set_dont_use`: repeat those in `score`
  after it.
- **Compare each candidate's `constraints.sdc` with iteration 0's.**
  `write_sdc` lists every constraint the candidate was timed under.
  `--strict` catches a constraint boson could not apply. It cannot catch
  one the SDC never issued, for example a `set_max_delay` inside
  `if {[sizeof_collection ...] > 0}` after a rewrite renamed the registers
  the query selects. This holds in a process per candidate too. A
  candidate with fewer commands of any kind than iteration 0 was not
  scored on the same terms: keep it out of the ranking until the note
  says which constraint went and why the candidate no longer needs it.
- `exec ... --wait` prints one JSON record: `state` (`succeeded` or
  `failed`), the Tcl `result` (the error text when it failed), and
  clipped `stdout`. It exits nonzero when the command failed. Score only
  from the report files of a `succeeded` request.
- A `--timeout` that expires does not cancel the compile. Read
  `boson steer .boson-session result <id>` before sending the candidate
  again, or it is scored twice.
- A failed candidate needs no cleanup: the next `compile` replaces
  whatever it left.
- Iteration 0 scored twice in the session must give identical reports. If
  the session dies (check `session.log`), start a new one with the same
  frozen `setup.tcl`; scores do not depend on which session produced them.
- For parallel evaluations, start one session per GPU share, each with
  its own control directory.
- When candidates are different blocks with their own SDC, make the proc
  start with `reset_design` and pass that block's SDC to `compile -sdc`.
  Without `reset_design`, current boson keeps the earlier blocks'
  constraints too. `reset_design`
  keeps the libraries and clears the design, its constraints and
  design-scoped settings such as `set_dont_use`, so repeat those in the
  proc. Units set with `set_units` in one block's SDC stay for the blocks
  after it: when the SDCs do not all use the same units, state `set_units`
  in each.

Use one process per candidate (`boson --no-color -f eval.tcl > boson.log`,
the same reads followed by the proc's body) only when the installed boson
has no `boson steer` (`boson steer --help` fails), or when each candidate
must run on another machine. Then keep boson's caches on storage every run
sees: `help lib_cache` for the Liberty cache, and a persistent
`$XDG_CACHE_HOME` (default `~/.cache`) for the rest. A container that
starts with an empty home rebuilds them in every run. A run that spent a
third or more of its time reading libraries ends with a `SYS-121` note:
treat it as the signal to switch to one session.

### What the flow measures

- `compile` maps once and runs setup, design-rule and clock-gating hold
  repair; no `-effort` is the same as `-effort medium`. An extra
  `repair_timing -setup` after it is optional; decide once, before the
  baseline, and keep it the same for every candidate. When the user's flow
  continues past synthesis, append their steps unchanged.
- Power without activity is leakage only. For a power objective, use a
  VCD (or SAIF) from the **same workload** for every candidate, and
  regenerate it from that candidate's own simulation.
- Read `timing.json` before editing the next candidate. Check
  `schema_version`, `timing_complete` and `warnings`; do not turn null
  slack or an empty path sample into a passing score. Keep `report_qor`
  for design-wide WNS/TNS: traceback groups summarize the reported sample.

## Find expensive logic before editing

Use `compile -provenance`. If `help report_area` lists `-by`, start with
`report_area -by rtl_line` and inspect large groups by instance or operator.
Keep unknown groups in the total. Use the datapath block ID when available
because separate blocks can have the same label.

For power, run `report_power` on one workload, then
`write_design_tables out/busy -tables {cells pins nets} -format parquet`.
Use a fresh directory per workload. Inspect `schema.parquet` for the
columns below before using this DuckDB query.

```sql
SELECT n.name, n.toggle_rate_per_ns, n.switching_power_w,
       c.name AS driver, c.rtl_origin, c.rtl_instance
FROM 'out/busy/nets.parquet' n
LEFT JOIN 'out/busy/pins.parquet' p ON p.pin_id = n.driver_pin_id
LEFT JOIN 'out/busy/cells.parquet' c ON c.cell_id = p.cell_id
ORDER BY n.switching_power_w DESC NULLS LAST
LIMIT 20
```

Look for logic that toggles while idle. Check the workload covers those
signals. Net switching includes externally driven loads. Adding cell
switching or the manifest residual to that sum counts power twice.
Rank cells by `internal_power_w` or `static_power_w` to investigate
internal power or leakage. Missing measurements are null.

## Replay area and workload power

Use this probe on small, trusted, self-contained single-file designs.
Run a baseline replay with the original RTL on both sides before starting
a search. Check the installed build's capabilities on that replay.

* Area needs structured timing, equivalence, QoR and area reports plus
  priced cell tables. Run `--objective area` without `--workload` if
  workload reports are unavailable.
* Any `--workload` needs `report_power` with `activity.vcd_coverage.rtl`
  and power attribution in the cell export. Leakage uses the measured
  `static_power_w` column. Total power also requires `dynamic_w`,
  `internal_power_w`, `switching_power_w` and the `unowned_switching`
  manifest entry. Missing coverage or placeholder power columns leave
  the run unscored.

Run the probe from the project directory so relative SDC `source` paths
resolve. Freeze the Liberty order, SDC, top, Boson build, testbench and
workload list before search. The probe hashes the listed files. Freeze
and hash sourced constraint files separately. Repeat the final comparison
in fresh processes.
Run separate experiments for each objective and track. The RTL track
fixes medium effort and automatic adder topology.
The joint track also allows one adder topology override, for example
`--track joint --topology ripple`. Both compare to the same automatic baseline.

```sh
python3 scripts/cost_probe.py --top dut --gold original.sv --candidate revised.sv \
  --liberty cells.lib --sdc fixed.sdc --track rtl --objective power --scope tb/dut \
  --workload idle gold_idle.vcd revised_idle.vcd \
  --workload busy gold_busy.vcd revised_busy.vcd --out replay-01 --summary
```

* `--summary` prints one JSON record and preserves the full `score.json`.
  Compare `baseline` and `candidate` using the key named by `metric`.
  Read individual workloads under `candidate.workloads`. When parsing
  `as_json report_power` directly, select `data.total_w` on the
  `report_power` envelope. A recursive search for `total_w` also finds
  group subtotals. Keep every eligible result and select the best score
  for the requested objective after the search.
* `area` minimizes mapped cell area in µm². Workloads are optional.
* `power` minimizes the equal-weight mean of total watts across workloads.
  `leakage` scores the mean leakage watts separately on those workloads.
  Check each workload for regressions. Positive `saving` is an improvement.
* Supply RTL VCDs from each variant's own simulation. Verify equal work,
  clock rate, analysis interval, reset and known values independently. Signal
  matches establish name coverage only. Use a DUT scope containing only
  resolvable signals. The probe rejects mapped integrated clock gates for
  power until the gated activity has an independent check.
* Inspect `score.json`, raw reports and logs. A null origin groups unattributed
  cells. When component columns are available, the report reconciles cell
  leakage, internal and driven switching with design totals, keeping clock,
  input and undriven switching separate. Older tables supply area only.
  Leakage runs reconcile just the leakage column. A missing internal model
  disqualifies a total power estimate and leaves leakage eligible.
* A nonzero exit means unscored. Inspect both proof verdicts, timing and
  design rule checks, cell pricing and VCD coverage before retrying in a
  new output directory.
  The default for both proofs is `-init unknown`. Select `--init zero` only
  when the design contract justifies that initial state for both variants.
  Check emitted constraints in both directories if strict replay rejects a
  difference. Keep trials with unresolved proofs or missing data out of rankings.
  Check the winner with a reference tool before relying on small differences.

## Optional: cross-check the final

If a second synthesis flow is available, run the
baseline and the final through it too. RTL tuned against one evaluator
doesn't always transfer to another. Report both, and don't claim a
general win from one flow.

## Reporting back

Report the objective and constraints, the baseline and final metrics,
and the ledger. List the 3–5 changes that mattered and the dead ends.
Give the final sha and its rerun, the sign-off verdict (PROVEN / BOUNDED /
FAIL, with the simulation volume), and the full diff.
