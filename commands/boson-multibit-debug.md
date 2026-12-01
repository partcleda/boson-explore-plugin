---
description: Find out why boson's netlist has few or no multi-bit registers — whether banking ran at all, whether boson sees and can use every multi-bit cell in your Liberty files, and why each flop stayed single-bit.
argument-hint: <lib files...> [mb_debug directory from multibit_debug.tcl]
---

Run the `boson-diagnose` skill's multi-bit banking method
(`references/multibit-banking.md`). Use an existing `mb_debug/` directory only
when the user confirms it comes from the compile being diagnosed. Otherwise
give them the one line to source `multibit_debug.tcl` in their boson session
after that `compile` (it changes nothing in the session), and wait for fresh
reports. Then run `multibit_census.py` on the Liberty files below with
`--report-lib` and `--boson-log` pointing into that directory. Report the bits held in
multi-bit cells today, the flops banking would merge, the flops left
single-bit by reason, and every finding with its count. Say which of the
three causes applies: banking never ran, the library's multi-bit cells are
not usable, or the flops do not qualify. Offer `multibit_summary.json` (counts
only) for partcl; never send anything without a yes.

Arguments: $ARGUMENTS
