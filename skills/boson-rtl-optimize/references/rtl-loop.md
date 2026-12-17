# Native RTL search with Boson

Use this path after [choosing the evaluator](evolve.md#choose-the-evaluator).
You choose which architecture to try and explain the evidence. The installed
`boson rtl-loop` owns candidate snapshots, formal proof, scoring, ranking
and history. Run the CLI from one private working directory throughout.

## Start or resume

**Existing workspace?** Run `boson rtl-loop briefing` first. Check
`boson rtl-loop status --json` for the design, policy, best eligible trial,
remaining attempts and running trials. Match the frozen inputs and the
user's budget. Continue from recorded results. Never reinitialize a run
to reset its budget. Keep the workspace, reports and exports out of git.

For a new search, check `boson rtl-loop init --help`. Use trusted inputs,
a supported Linux host with Landlock ABI 3+, Python 3.9+ and a consistent
Boson binary and CPU/GPU mode. Running Python rewrites via `try --program`
also requires libseccomp. This example uses a restored tree with `--rtl`.
Put the self-contained RTL tree in `rtl/`.
The file list `rtl/files.f` names one source per line relative to itself.
Keep includes inside the tree. Supply a standalone SDC and repeat `--lib`
and `--clock` for each required library and clock. The default workspace
is `.loop/` outside the RTL tree. It contains source and library copies.
For another location, place `--run DIR` before the subcommand every time.

Example for a single-clock design with a 15% area allowance, ten attempts
and a 30-minute search. Translate the user's actual limits into the policy
and budget before running. The default policy prioritizes setup slack.
Create a new policy file for this Fmax objective.

```json
{"objectives":["max:fmax_mhz","min:area"],"limits":{"area":{"max_ratio":1.15}}}
```

Save it as `policy.json`. Lint and test the original and check the
[equivalence gate](evolve.md#never-change-the-function) against mutants.
Then measure the baseline and independently confirm it before editing.

```sh
boson rtl-loop init --rtl rtl --filelist files.f --top dut --lib cells.lib \
  --sdc design.sdc --clock clk --policy policy.json --budget 10 --wall-s 1800
boson rtl-loop status --json
boson rtl-loop export --best --to baseline-check
```

Check that the baseline verified. If the baseline is outside a hard cap,
export may have no eligible result. Repeat that measurement separately
under the same inputs and preserve the cap. Investigate any mismatch
before searching. Allow time for setup and final confirmation in the
user's end-to-end deadline.

For minimum area at fixed timing, use `min:area` with an appropriate
`wns_ns` minimum. Confirm hold and design rules separately. For workload
power, use the [workload flow](evolve.md#replay-area-and-workload-power)
if the CLI only supports assumed switching activity. Never substitute
an assumed toggle rate for a requested workload.

## Make one decision per trial

Short commands below use the `boson rtl-loop` prefix.

1. **Choose a verified parent.** Read `briefing`, `frontier` and
   `history`. Check the legal flag and constraints separately from Pareto
   membership. Use `diff` and `explain` to compare a promising parent
   with a structurally different alternative. Borrow one idea from the
   alternative if it addresses the parent's bottleneck. Treat agent notes
   as hypotheses and verify them against reports.
2. **Find the bottleneck.** Read the [traceback guide](rtl-traceback.md).
   Inspect the parent's limiting path, near-critical alternatives, coverage
   and RTL provenance. Identify one change, its expected benefit and a
   likely downside. For example, changing `a + (sel ? b : c)` to
   `sel ? (a + b) : (a + c)` can shorten the select path at an area
   cost. Check widths and signedness before trying it.
3. **Restore a fresh copy.** Here the parent is `v0`. Use actual trial
   IDs and unused destinations on every iteration.

```sh
boson rtl-loop briefing
boson rtl-loop frontier
boson rtl-loop reports v0 --to reports-0
boson rtl-loop restore v0 --to edit-1
```

4. **Edit existing RTL files in `edit-1/` only.** Preserve the file list,
   interfaces, latency, reset behavior and constraints. Review the diff,
   lint the change and run directed lockstep simulation against the original.
   Keep those results in a private log keyed by request ID, including
   failed gates. Submit only a passing edit. The CLI runs its own proof
   against the frozen original before scoring.

```sh
boson rtl-loop try --from v0 --rtl edit-1 --request late-select-1 \
  --why "Move select after the adder to shorten the select path within the area cap"
```

5. **Read the returned ID and verdict.** On interruption, check `history`
   for the request before retrying. Only reuse the same request ID with
   identical inputs. A rejected or unknown proof earns no score. Use
   `inspect` to diagnose failures. For a verified `v1`, compare it with
   its parent and check whether synthesis actually changed the circuit.

```sh
boson rtl-loop inspect v1 --json
boson rtl-loop explain v1
boson rtl-loop diff v0 v1
boson rtl-loop search --same-mapped-as v1
```

6. **Record what changed and branch again.** Use the observed result in
   `annotate`. For instance, if the fingerprint stayed the same, record
   that finding and try a different architecture.

```sh
boson rtl-loop annotate v1 --finding "Same mapped fingerprint as v0" \
  --next "Inspect the shared decoder before another arithmetic edit"
```

Avoid edits that repeatedly produce the same netlist. Try another parent
if the incumbent stalls. Reject apparent improvements from lost constraints,
coverage changes or a switch of limiting clocks. Compare multi-clock
designs under the same clock ratios and reference clock. If you cannot
rank the target faithfully, use a separate compatible evaluation.
Stop at the user's attempt or time limit, whichever comes first.

## Confirm and deliver

Wait for active trials to finish. Run `boson rtl-loop export --best --to verified`
to confirm an eligible candidate. Check the returned ID and any skipped
candidates. Match the exported RTL to its external lint and simulation
evidence. Commit only the intended source diff. Rerun the target flow and
perform the [final formal and simulation checks](evolve.md#never-change-the-function)
with a generous proof timeout and long directed and random tests.
Report the selected trial and commit, baseline, constraints, budget spent,
rejected trials and remaining uncertainty. Include the
[requested sign-off evidence](evolve.md#reporting-back).

## Optional storage and analysis

Check each command's help in the installed build. Skip absent features.
Keep the default report retention when every original artifact is required.

- If `init --help` offers both options, choose `--retention selective
  --keep-recent 2` at initialization to retain compact summaries and
  selected full checkpoints. If available, use `keep v1` before its
  reports expire. On builds supporting regeneration, `reports v1 --to detail-1`
  can regenerate missing reports. Reserve time for recompilation and
  investigate any verification mismatch.
- If `boson rtl-loop index --help` lists the options, use
  `boson rtl-loop index --to analytics .loop` followed by
  `boson rtl-loop index --to analytics --verify`. Keep analytics private.
  Read `analytics/summary.json` without extra dependencies. DuckDB is
  optional for querying the generated views with
  `duckdb -init analytics/views.sql`. Check the library, constraints,
  activity and evaluator identity before comparing trials across workspaces.
