# Multi-bit banking: does boson see and use the library's multi-bit cells?

Use this when boson's netlist has many more instances than a reference netlist
of the same design, its register bits are almost all in single-bit flops, or
the sequential and combinational area split looks unlike the reference tool's.
Three different things produce that picture, and they need different fixes:

1. **Banking never ran.** boson banks only when asked. A flow script written
   for another tool does not ask: its multi-bit options and commands are
   unknown to boson, which reports them (CMD-601 for an unknown app option,
   CMD-101 for an unknown command) and carries on with every flop single-bit.
2. **The library's multi-bit cells are not usable.** boson banks onto cells
   modelled with a Liberty `ff_bank` group. A multi-bit cell modelled another
   way, marked dont_use, or in a file the flow never loads is not a bank.
3. **The flops do not qualify.** Banking ran and the banks exist, but the
   flops are in a scan chain, have no bank of their flavor, sit in groups too
   small to fill a bank, or are too far apart or too critical.

The method reads the same facts from both sides: what the Liberty files
declare (`multibit_census.py`, which never runs boson), and what boson reports
for them (`multibit_debug.tcl`, which changes nothing in the session).

## Run it

In the boson session, right after `compile` (or after `read_liberty`,
`read_verilog <compiled netlist>` and `link_design`):

```tcl
source <plugin>/skills/boson-diagnose/scripts/multibit/multibit_debug.tcl
```

It writes `mb_debug/` (set `mb_out` first to choose another directory):

| file | command | what it answers |
|---|---|---|
| `app_vars.rpt` | `report_app_var *multibit*` | is banking on, and with which settings |
| `lib.rpt` | `report_lib` | every cell boson read from the Liberty files (`s` sequential, `d` dont_use) |
| `dont_use.rpt` | `report_dont_use -verbose` | which cells are banned, and whether the library or a `set_dont_use` bans them |
| `inferencing.rpt` | `report_multibit_inferencing` | how many register bits are in multi-bit cells today, by cell width |
| `sequential.rpt` | `report_sequential` | one row per register: library cell, bits, clock edge, scan or not |
| `reference.rpt` | `report_reference` | every library cell the design uses, with counts and area |
| `banking.rpt` | `bank_multibit_flops -report_only` | message SYN-802: the bank widths boson can use, the multi-bit cells it cannot use and why, and how many flops stay single-bit for each reason. The design is unchanged |
| `banking_detail.txt` | (the file SYN-802 names) | every group, every bank with its member-to-bit mapping, every skipped flop with its reason |

A command an older boson does not have is recorded as `NOT RUN` in its file
and the rest still run; update boson to get it.

Then, outside boson, give the census the same Liberty files the flow passes to
`read_liberty`:

```sh
P=<plugin>/skills/boson-diagnose/scripts/multibit
python3 $P/multibit_census.py lib_a.lib lib_b.lib.gz \
    --report-lib mb_debug/lib.rpt --boson-log mb_debug/banking.rpt --out mb_debug
```

It prints the multi-bit cells by model, width and flavor; for each single-bit
flop flavor (scan or not, async clear and preset, clock edge) the `ff_bank`
widths the library offers; boson's SYN-802 summary; and the findings. It exits
1 when a check against boson finds something. Without the two `--` options it
is a census of the files alone. Each cell is looked up in `lib.rpt` under its
own library; a library with no section there counts as not loaded. If `lib.rpt` holds no cell table (the command did not run), the
census says so and skips the loaded-cell check instead of calling every cell
missing.

## Read the result

Start with `inferencing.rpt` and `app_vars.rpt`.

| you see | meaning | what to do |
|---|---|---|
| 0% of the bits in multi-bit cells, `EXPERIMENTAL_multibit_banking` is `false`, and the compile log has no SYN-802 summary that starts `Banked` | banking never ran | `set_app_var multibit_banking true` before `compile` (banks at the end of every compile), or run `bank_multibit_flops` after it. Search the log for CMD-601 and CMD-101: a multi-bit option or command from another tool's script that boson did not know is the usual cause |
| 0% of the bits in multi-bit cells, and the compile log has a SYN-802 summary that starts `Banked` | banking ran and left no bits in multi-bit cells | read that SYN-802 summary and the rows below. A summary that starts `Would bank` is from `-report_only` (this method runs one): it predicts what could merge and changes nothing |
| SYN-802 says the library declares no multi-bit ff_bank cells at all, and the census lists multi-bit `ff_bank` cells (finding `NO BANKS SEEN`) | boson did not load them | compare the census's file list with the flow's `read_liberty` list; a `NOT LOADED` finding names each missing cell |
| SYN-802 says the library declares no multi-bit ff_bank cells at all, and the census lists multi-bit cells of other models only | the Liberty files offer no `ff_bank` to bank onto; this says nothing about which cells boson loaded | check `NOT LOADED` and `lib.rpt` first, then see `NOT AN FF_BANK` for the cells that are loaded |
| finding `NOT LOADED` | the cell is in the Liberty file but not in `report_lib` | the file was not read, or boson dropped the cell: read the `read_liberty` messages for that file. Report it |
| finding `NOT SEQUENTIAL IN BOSON` | boson loaded the cell but did not recognise a register in it | report it with the cell's model from the census |
| finding `AMBIGUOUS IN REPORT` | two loaded libraries have the same library name and list the cell with different attributes | the census cannot tell which one the flow uses; check each library's `dont_use` for that cell by hand |
| finding `DONT_USE IN SESSION` | a `set_dont_use` of the script bans the bank cell | `report_dont_use -verbose` names the pattern; remove it or narrow it |
| finding `WIDTH NOT USABLE` | the Liberty files declare `ff_bank` cells of a width boson does not list as a bank width | the matching `CANNOT USE` line gives boson's reason. Report it |
| finding `CANNOT USE` / `NOT AN FF_BANK` | multi-bit cells boson sees but cannot bank onto: a multi-bit `statetable` with no `ff_bank`, one `ff` group per bit, a scan layout it cannot resolve, a pin with no role | not fixable in the script. Report the reason and the counts (they are in `multibit_summary.json`) |

When the banks are usable, the "left single-bit" lines of SYN-802 say why flops
did not bank:

| reason | meaning | what to do |
|---|---|---|
| plain D flop; library multi-bit cells are scan | every bank in the library is a scan cell | map registers with `compile -scan` (scan pins tied inactive), then bank |
| scan flop in a chain / scan-in driven by a live net / scan-out connected | the flop is already stitched into a scan chain | bank before scan insertion |
| scan enable tied ACTIVE | the flop loads its scan input, so it is not a functional register | check the tie-offs in the netlist |
| no flavor-compatible multi-bit bank cell | no bank with this flop's combination of clear, preset, output polarity and threshold-voltage class | the census's flavor table shows which flavors have no `ff_bank` widths; a library limit in any tool |
| complex next_state (enable/mux-D flop) / extra control pin(s) | a flop with a synchronous enable or a data multiplexer inside the cell | not banked by boson today. Report the count |
| too few compatible flops left to fill a bank | the group (same clock net and edge, same clock-gating or enable domain, same async control nets) is smaller than the smallest bank | expected for small groups; fine-grained clock gating makes many of them |
| every bank would stretch past the distance limit | placed design: members sit farther apart than `multibit_banking_max_distance_um` | raise the limit, or bank before placement |
| setup slack below the banking margin / output load over the bank cell's max_capacitance | timing-driven banking kept the flop single-bit | intended; see `multibit_banking_slack_margin_ps` |
| dont_touch or size_only instance / dont_touch library cell | protected by the script or the library | intended |

`banking_detail.txt` lists each skipped flop with its reason, so a reason can
be traced to registers and their RTL.

Compare like for like before calling a difference a boson defect: the same
Liberty files, the same scan setting, and banking turned on in both tools. A
netlist with scan flops against one without, or one banked against one not
banked, differs in sequential area and instance count before any tool
decision does.

## Report and feedback

Report the three numbers first: the bits in multi-bit cells today
(`inferencing.rpt`), the flops banking would merge (`banking.rpt`), and the
flops left single-bit by reason. Then each finding with its count.

The reports name library cells and design instances, so they stay on the
user's machine. `multibit_summary.json` holds counts only (models, widths,
flavors, finding kinds, and from SYN-802 the cells boson cannot use and the
flops left single-bit; no library, cell, pin or instance names) and can be
shared as it is. Anything else for partcl goes through the journal debug's
anonymizer ([privacy.md](privacy.md)). Never send anything without the user's
explicit yes.

## Skill feedback

Fill in the skill's feedback section (see SKILL.md). Coverage for this method:

```sh
python3 $F coverage --from-json mb_debug/multibit_summary.json --pick libraries,flop_cells,findings
```

Never include library text, cell names or instance names.
