# Evolutionary RTL optimisation with boson

You rewrite the RTL; boson scores each rewrite. You keep the best one and
iterate within a fixed budget. Every candidate must be **provably the same
design** at its ports before it gets a score. A faster design that computes
something different is not a result.

## Set up before the first edit

- **Objective**, pick one: max Fmax, min area, or min power. Optionally add
  caps on the others (e.g. maximise Fmax with area ≤ baseline + 15 %).
  - Fmax = 1 / (T − WNS), with T the clock period and WNS the worst setup
    slack after the frozen flow, both in ns.
  - Tie-break: among candidates within ~0.5 % of the best objective, take
    the one that is best on the secondary metric.
- **Budget**: a fixed number of scored evaluations, plus a wall-clock cap.
  Gate-only runs (no boson) are free.
- **Freeze** the SDC, the clock, the Liberty set and the flow script.
  Record their hashes. Only the design's own RTL files are editable.
- **Pick the clock so the baseline clearly misses it** (tens of percent
  short). Repair stops once timing is met, so at a loose clock every good
  candidate saturates at 1/T and the loop ends up ranking noise.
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
  2. **Formal sequential equivalence** against the original, comparing
     the outputs every cycle from reset, with all inputs free. Use
     boson's own `check_equivalence` first (see
     [Formal equivalence with boson](#formal-equivalence-with-boson)
     below): it reads both RTL versions directly and usually answers in
     milliseconds to seconds. When it says UNKNOWN, fall back to a miter
     in another tool (Yosys/EQY/SBY). **Keep that miter sound.** Don't
     ignore X on the gold side (`-ignore_gold_x`) and then zero undefined
     values. Together they turn the X-mask into `gold == 0` and hide every
     0→1 difference. If you zero undefined values (`setundef -zero`), do
     it on both copies before building the miter. Report PROVEN or
     BOUNDED(k) honestly: BOUNDED only means no difference was found
     within k cycles.
  3. **Lockstep co-simulation** against the original, comparing every
     output bit at every clock edge. Pulse every reset at time 0 and again
     mid-run. Random seeds aren't enough: add **directed configuration
     corners**, i.e. every mode, divider, clock ratio, format or CSR
     setting the block supports, plus back-pressure and error paths. Some
     non-equivalent candidates pass random stimulus and fail only on a
     corner.
- Test the gate itself first. It must PASS the original and FAIL a few
  hand-made mutants, including a 0→1 output flip.

## Formal equivalence with boson

boson has a sequential equivalence checker built in: `check_equivalence`
(boson 1.1131.1 and later). If `help check_equivalence` doesn't find it,
the installed boson is older; use the fallback miter. It needs no
Liberty file and no GPU when both sides are RTL. It pairs registers by
simulation and induction, not by name, so renamed, merged, retimed or
re-encoded state is fine. Only the ports must keep their names.

```tcl
# gold/ holds the original RTL, cand/ the candidate, each with the same
# eqv_top.sv wrapper (below); `include resolves beside each wrapper
puts [check_equivalence -gold gold/eqv_top.sv -gate cand/eqv_top.sv -top eqv_top]
```

**Start it from reset.** `check_equivalence` starts both designs from
an all-zero power-on state and leaves every input free from cycle 0,
reset included. It does not assume that reset is applied first. A
candidate whose reset value isn't all zeros (a one-hot state register,
a register that resets to 1) then fails even though it is equivalent from
reset. Wrap each side in the same small top that forces reset in the
first cycle, and compare the wrappers:

```systemverilog
// eqv_top.sv: the same file in gold/ and cand/, beside that side's RTL
`include "top.sv"            // that side's top module
module eqv_top(input clk, input rst, /* every other port of top */ ...);
  reg started;               // 0 at power-on, 1 from the second cycle
  always @(posedge clk) started <= 1'b1;
  top u (.clk(clk), .rst(rst | ~started), /* .port(port) for the rest */ ...);
endmodule
```

For an active-low reset, use `.rst_n(rst_n & started)`. With several
resets, force each of them from `started` in the same wrapper. A register with no
reset starts at 0 in both designs, which is an assumption.
`-init unknown` drops that assumption, but it also leaves `started`
unknown, so don't combine it with the wrapper. When the original
already behaves the same from any start (a purely combinational block,
or every register reset), the wrapper changes nothing.

**Read the verdict literally:**

| `check_equivalence` says | means | do |
|---|---|---|
| `EQUIVALENT` | proven for every input sequence from the start state (the `Method` line says how: `SignalCorrespondence`, `KInduction(k=…)`, `Pdr`, …) | record PROVEN (boson) and go on to co-simulation |
| `NOT_EQUIVALENT (counterexample at cycle N, verified)` | a real difference, replayed on both designs | reject the candidate. The printed per-cycle inputs are a ready-made directed test; add it to the co-simulation set |
| `NOT_EQUIVALENT (… unverified)` | the checker found a difference it could not replay | treat it as unproven: confirm it with the fallback miter or a simulation of the trace before rejecting |
| `UNKNOWN` | not proven and not disproven within its limits | not a pass. Run the fallback miter; report BOUNDED(k) or FAIL from it, never PROVEN |

- In a script, `check_equivalence -quiet` returns `1`, `0` or `-1`
  (EQUIVALENT, NOT_EQUIVALENT, UNKNOWN). Treat anything other than `1`
  as a fail of the gate.
- Run it on the original against itself before the loop, together with
  the mutants above. On a large block it can return UNKNOWN even for two
  identical copies (picorv32 does after about 25 s on boson 1.1134). If
  so, use the fallback miter for this design, and say so in the report.
- `-blackbox <module>` treats a submodule both sides share unchanged as
  a cut point, which shrinks the proof. Use it only for modules the
  candidate didn't touch.
- `-max_k` and `-max_bmc` raise the induction and BMC depth when the
  answer is UNKNOWN on a design that is otherwise small.
- After `compile`, a bare `check_equivalence` compares the RTL you
  compiled with boson's mapped netlist. This checks boson's synthesis,
  not your candidate. It is cheap to add to the final's sign-off. Report
  a NOT_EQUIVALENT there to partcl (`report_feedback`) rather than
  rejecting the candidate. On boson 1.1134 it stops with `SYN-999 ...
  has no Liberty function` when the netlist has integrated clock gates
  whose Liberty cell is described by a `statetable` (sky130's
  `dlclkp`). That's a gap in the checker, not a difference: say the
  netlist check didn't run, and don't turn off clock gating in the
  scored flow to get around it.
- At sign-off, also prove the final with an independent tool when one is
  available. A proof from boson's checker and boson's scores come from
  the same vendor.

## Anti-gaming

- Don't touch the SDC, the clock, I/O delays, case analysis, or the flow
  script. Only RTL edits count.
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

## The loop

1. **Read the critical path first.** Prefer Boson's native
   `report_timing -format json` from the last candidate run, and
   `-format rtl` for a readable summary. Inspect `start_rtl`, `end_rtl`
   and `points[].rtl` for source files, lines and snippets; use path
   delays and bus-bit groups to choose a hypothesis. Before the first
   evaluation, read the [native timing traceback guide](rtl-traceback.md)
   for availability checks, match kinds and missing-data handling. A
   name match is a source hint, not proof of exact compiler provenance.
2. **One hypothesis per candidate.** Make one change (or one small
   coherent set) that targets that path. Run the free gate if the change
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
   paths, combine partial wins, or trade unused area for speed.
7. **Declare the final as an explicit commit** (`final: <sha>`). Rerun the
   flow on it and confirm the numbers reproduce. Then sign it off with a
   much longer run than the in-loop gate: a long or unbounded formal proof
   plus long random and directed simulation. Report the verdict as is.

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

## Running boson

Verify flags with `help <cmd>` in the boson shell, including
`help report_timing rtl` and `help report_timing json`. Run the same script
for every candidate in its own output directory
(`boson --no-color -f eval.tcl > boson.log`), retaining the report files with
the candidate commit and frozen input hashes:

```tcl
foreach lib $LIBS { read_liberty $lib }
compile rtl/a.sv rtl/b.sv -top TOP -sdc design.sdc -effort medium
# repair_timing -setup                         ;# optional extra repair; freeze the choice
update_timing
if {[report_timing_status -quiet] ne "complete"} { error "Timing did not complete" }
puts [report_qor]                ;# setup WNS / TNS -> Fmax
puts [report_timing -format rtl -max_paths 10]
report_timing -format json -max_paths 10 -file timing.json
puts [report_area]               ;# total cell area
puts [report_power -vcd sim.vcd] ;# add -vcd_rtl if the VCD names RTL signals
write_verilog netlist.v
```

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
