---
name: boson-rtl-optimize
description: Use when the RTL itself should change, with boson as the judge — "fix the RTL so it meets X ns", "pipeline whatever is on the critical path", "get this block to N MHz, edit the design if you have to", "optimise this block's RTL for Fmax / area / power", "run an RTL optimisation loop", "rewrite it until it's faster, area within +15 %". Edit → check → boson probe loops where every change is a reviewable diff with a before/after table.
---

# Changing the RTL with boson as the judge

## Pick the mode, then read its reference

| the user wants | read |
|---|---|
| meet one timing target with the fewest, smallest edits; every edit reviewed | [references/meet-timing.md](references/meet-timing.md) (`scripts/timing_probe.py`) |
| a budgeted search for the best RTL against an objective (max Fmax, min area or min power, with caps), each candidate equivalence-checked | [references/evolve.md](references/evolve.md) |

For budgeted search, check `boson rtl-loop --help` and follow the
[evaluator choice](references/evolve.md#choose-the-evaluator). On compatible
builds the [native workspace](references/rtl-loop.md) manages proof, scoring
and trial history. Claude chooses parents, proposes edits and records findings.

For a final logical synthesis comparison of area, workload power or leakage,
use [the cost replay](references/evolve.md#replay-area-and-workload-power)
on small single-file designs. Keep RTL-only and synthesis tuning results separate.

Both read paths back to source with boson's native RTL traceback:
[references/rtl-traceback.md](references/rtl-traceback.md). On large blocks
(1M–5M cells), keep per-candidate artifacts compact and reload checkpoints on
demand with the two-tier session + Parquet loop:
[references/session-parquet-loop.md](references/session-parquet-loop.md)
(`scripts/diff_tables.py`). Both modes can iterate on a piece of the block
first: [references/work-locally.md](references/work-locally.md).

## Rules for both modes

1. **Try the non-RTL levers first** (parameters, `boson-close-timing`'s
   effort ladder: medium, `-retime`, high, an extra `repair_timing -setup`), or
   confirm the user already has. Locate the critical path in source with
   `compile -provenance` and `report_provenance` before editing.
2. **Work on a branch with a clean tree.** Every iteration ends in a diff the
   user can read.
3. **Never change behaviour silently.** A pipeline stage or any latency,
   port or reset change needs the user's explicit OK. Say plainly what was
   verified (tests, lint, equivalence) and what was not.
4. **One change per scored run**, so each result is attributable.
5. **Confirm the winner in the target flow** (the baseline effort and
   steps), and say which flow produced each number.
6. When the question is whether a deep path is the RTL's fault or boson's,
   run `boson-diagnose` (minimal repro) before editing.
7. **Use one evaluator throughout.** With `rtl-loop`, let Boson manage
   the evaluation processes. For manual search or timing probes, reuse a
   warm session when possible. See the [session setup](references/evolve.md#keep-one-boson-session-for-the-whole-loop).
8. **Iterate on a piece when the block is slow or a path is stuck.** You
   can cut a hard path into a minimal repro, or take one submodule at a
   time, run boson and your other tools on just that, and iterate there
   before integrating the result into the block and continuing at block
   scale. Only a block-scale score in the target flow counts.
   [references/work-locally.md](references/work-locally.md) says how to
   cut the piece so its score means something.
9. **Ask boson first.** For any command, flag or error, search boson's own
   help — `help search <words>`, then `help <command>`, and `help
   <MESSAGE-ID>` for any error's ID — before concluding boson lacks it.
   The full ladder is the `boson-help` skill.
10. **Watch for and rewrite Boson script, SDC and RTL inefficiencies.**
    Load all Liberty files in one `read_liberty {*}$libs` call, use native
    bulk reports (`report_area`, `report_qor`, `report_gates`,
    `report_reference`) instead of per-cell `get_attribute` loops, batch
    repeated SDC lines, and write Boson-friendly RTL (behavioral arithmetic,
    balanced reductions, end-folded accumulations, direct one-hot instead of
    encode-then-decode, behavioral RTL straight to `compile`). Flag any
    inefficiency you spot in the user's harness or SDC and offer a rewrite.
    See [efficient-flows.md](../boson-help/references/efficient-flows.md).

## Skill feedback (last step, every run)

Before reporting, record what this skill did not cover: every step you took
that it did not prescribe (with the reason), a question it had no method
for, guidance that failed or misled (with the error), and inputs or coverage
you needed and did not get. The reference you followed lists its coverage
keys.

```sh
F=<plugin>/feedback/skill_feedback.py
python3 $F init --skill boson-rtl-optimize --question "<the user's question>"
python3 $F add off_script|missing_framework|wrong_guidance|missing_input --what "..." [--why "..."] [--error "..."]
python3 $F coverage <the reference's keys>
python3 $F outcome yes|partly|no --iterations <n>
python3 $F render
```

End the report with the rendered section, "none" lines included. Then offer
once to share it: `python3 $F share` (add `--map name_map.json` when a debug
bundle's map exists) writes an anonymized copy and a `submit.tcl` that sends
it with boson's `report_feedback` when the user sources it. Never send or
source it without the user's explicit yes. See `feedback/README.md`.
