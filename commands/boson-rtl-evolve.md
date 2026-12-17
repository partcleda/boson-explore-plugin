---
description: Evolve the RTL against a PPA objective (Fmax, area or power, with optional caps) with boson as the evaluator. Every candidate passes an equivalence gate before it is scored.
argument-hint: --rtl files --top name --sdc file --objective fmax|area|power [--cap area=+15%] [--budget N]
---

Run the `boson-rtl-optimize` skill in evolve mode. Read
`references/evolve.md` for the shared gates and evaluator choice. Check
`boson rtl-loop --help` first. Use `references/rtl-loop.md` for supported
native searches, starting with `briefing` when resuming. Use the manual
`boson steer` workflow for older binaries or incompatible target flows.

Freeze the inputs and score the original first. Keep one hypothesis per
candidate, lint, prove equivalence and run directed lockstep simulation.
Honor the attempt and time limits across resumes. Commit the final RTL,
rerun it in the target flow and report the sign-off evidence.

Arguments: $ARGUMENTS
