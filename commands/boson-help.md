---
description: Find or understand a boson command, flag, app variable or error through boson's own help, or audit Tcl/SDC/RTL for boson inefficiencies.
argument-hint: <what you are trying to do, error text / message ID, or script/SDC/RTL to check>
---

Run the `boson-help` skill on the question below. If there is an error,
read its message ID first (`help <MESSAGE-ID>`); then climb the discovery
ladder — `help search <words>`, `help <command>` (then `options|examples`),
`help` topics, `describe_command <glob>`, and the shipped reference at
`/opt/boson/docs/reference` — until the command or answer is found. When
writing, reviewing or speeding up scripts, SDCs or RTL, also apply
`references/efficient-flows.md` to spot and rewrite common bottlenecks.
Only if the whole ladder comes up empty, record the gap with
`wish <verb> -why "..."` and say so. Never conclude boson lacks a
capability without finishing the ladder.

Arguments: $ARGUMENTS
