# RTL timing closure with boson

You are going to change the design, so the rules come first.

## Rules

1. **Exhaust the non-RTL levers first**, or confirm the user already has.
   A parameter (`-G TWO_CYCLE_ALU=1`, `-G BARREL_SHIFTER=0`), a higher
   effort, or the effort ladder of `boson-close-timing` may close timing with zero
   behavioural risk. Say which you tried.
2. **One edit per iteration**, probed immediately. Never stack three
   changes and probe once — you won't know which one mattered, and neither
   will the reviewer.
3. **Prefer edits that keep cycle-level behaviour**, in this order:
   restructure logic (balanced first-match tree, split a wide compare,
   one-hot a state test, isolate a rarely used operation) → move an
   existing register (retime) →
   **add a pipeline stage**. Adding a stage changes latency and any
   handshake around it; flag it explicitly as behaviour-changing and get
   the user's OK before you do it. Never present a latency change as a
   free fix. Preserve priority for overlapping conditions; a parallel case
   is safe only when exclusivity is established.
4. **Work on a branch / clean tree.** `git status` before touching
   anything; if the tree is dirty, ask. Every iteration ends with a diff
   the user can read.
5. **Verify beyond timing.** If the project has a testbench, lint, or
   simulation command, run it after every accepted edit (ask for the
   command if you don't know it). boson's timing says nothing about
   function, but boson can check it: for an edit that keeps cycle-level
   behaviour (rule 3's restructure and retime steps), prove it with
   `check_equivalence` against the previous revision, wrapped to start
   from reset, as in evolve mode's
   [Formal equivalence with boson](evolve.md#formal-equivalence-with-boson).
   Report EQUIVALENT, NOT_EQUIVALENT or UNKNOWN as it printed. A pipeline
   stage changes latency, so it can't pass; say so instead. Say plainly
   that no equivalence check was run unless one was.
6. **Confirm in the target flow.** Probe at the flow's own effort (the
   probe defaults to `-effort medium`, the standard compile), so the number
   you iterate on is the number you ship. Re-run the accepted change exactly
   as the user's flow does (their effort and any steps after compile).
   Say which flow produced each number, and check the
   installed command help before changing the recipe.

## The loop

Prefer Boson's native RTL traceback over manually stripping register
suffixes or scraping the text report. Before the first probe, read the
[native timing traceback guide](rtl-traceback.md). Check
`help report_timing rtl` and `help report_timing json` in the installed
Boson; they describe source matching and the JSON schema.

After compiling the candidate in the same session and running the chosen
flow, collect these reports before editing its source files:

```tcl
update_timing
if {[report_timing_status -quiet] ne "complete"} { error "Timing did not complete" }
puts [report_qor]
report_timing -format rtl -max_paths 10 -file timing.rtl
report_timing -format json -max_paths 10 -file timing.json
```

Compile every candidate in that one session: a `compile` replaces the
previous design and keeps the libraries and the SDC the session read, so
only the first probe pays for reading them
([evolve.md](evolve.md), "Keep one boson session for the whole loop").

Save outputs in a separate directory for each candidate. Read
`timing.json`: validate `schema_version`, `timing_complete` and `warnings`,
then inspect `paths[].start_rtl`, `end_rtl` and `points[].rtl`. Follow the
matched file/line and snippet in the matching candidate revision. Use
`groups` to recognize repeated bus-bit paths, then inspect the individual
path points to decide ONE edit (rules 1–3). Recompile and re-probe under
the same constraints; compare design-wide WNS from `report_qor`, path
slacks and endpoint changes before keeping or reverting the edit.
Repeat until the target is met, then perform the final confirmation in
rule 6. An empty path sample or null slack is not evidence that timing met.

### Existing Python probe

`timing_probe.py` remains available for its text-derived stage summaries
and `--diff` workflow, or an older Boson without native traceback:

```sh
S=skills/boson-rtl-optimize/scripts
python3 $S/timing_probe.py --rtl <files> --top <top> --liberty <lib> \
    --period-ns <target> --paths 5 --json probe0.json          # baseline
# inspect the text-derived path summary, decide ONE edit (rules 1-3), make it
python3 $S/timing_probe.py ... --json probe1.json --diff probe0.json
# WNS better and no new worst endpoint? keep; else revert (git checkout) and try the next idea
# repeat until WNS >= 0; if the user's flow runs -effort high, confirm there:
python3 $S/timing_probe.py ... --effort high --diff probeN.json
# --extra-repair adds a repair_timing -setup after compile when the flow has one
# before pipelining by hand, check `--compile-extra -retime`: boson retimes registers without changing latency
```

Its `--json probe.json` is the helper's own schema, parsed from
`report_timing -format pt`; it is **not** Boson's native `-format json` and
does not contain native file/line matches. Do not pass native
`timing.json` to the helper's `--diff`. Its stage counts and retained net
names are heuristics; it may not recover a source signal after synthesis.

### Reading a path

- Start with the native launch/capture matches and source snippets. Use
  `kind` to distinguish a signal match from a nearby region or module
  hint. If a point is unmapped, search the reported net/cell names in the
  correct hierarchy; do not invent a source line by stripping a suffix.
- Slowest cells are wide AOI/OAI or mux cells with an RTL-named net like
  `alu_out`/`mem_wordsize` next to them: usually a priority `if/else if`
  chain or a case with overlapping conditions → inspect a balanced
  priority-preserving implementation; do not discard overlap semantics.
- A high-fanout net (hundreds of loads) that is an enable/reset/state bit:
  duplicate the register driving it or register a decoded version.
- An adder/comparator chain (many XOR/NAND/AOI stages on a `..._add`/`_lt`
  net): first run `boson-diagnose` (datapath audit) to see which architecture boson
  chose and whether a logic rewrite re-serialized it. That is a tool issue to
  report, not an RTL fix. If the structure is clean, the RTL fix is narrowing
  the operation or splitting it across a cycle (behaviour-changing).
- If the path starts or ends at a port with `set_input_delay` /
  `set_output_delay` in the SDC, the fix may be a constraint, not RTL.
- If it is unclear whether the depth comes from the RTL or from boson (a
  scan or accumulation far deeper than its function needs, or a full run too
  slow to iterate on), use `boson-diagnose` (minimal repro) first: compile the construct
  alone and A/B equivalent rewrites of it. A coding-style sensitivity is a
  tool issue to report, not only an RTL fix.
- If the path is the RTL's and each probe of the block is slow, iterate on
  the path's submodule or on a repro of its cone, then make the winning
  edit in the block and probe there ([work-locally.md](work-locally.md)).

## Reporting back

Show: the baseline probe line, one line per iteration (edit → WNS delta →
kept/reverted), the final target-flow confirmation, the full diff, and a
plain statement of what changed behaviourally (nothing / latency of X by N
cycles / interface Y) and what was and wasn't verified beyond timing.

## Skill feedback

Fill in the skill's feedback section (see SKILL.md). Coverage for this method:

```sh
python3 $F coverage probes=<n> kept_edits=<n> rtl_mapped_points=<mapped>/<total> wns_ps_start=<x> wns_ps_end=<y>
```
