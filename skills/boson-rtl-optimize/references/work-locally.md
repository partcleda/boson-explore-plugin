# Iterating on a piece of the block

A hint for both modes, not a required step. When the block takes minutes
to score, or one path has resisted several candidates, work on a smaller
design for a while: try many rewrites there in seconds each, then bring
the winner back to the block and carry on at block scale.

## Two ways to cut the piece

- **A minimal repro of a hard path.** Copy the path's logic into a small
  module: its launch registers, the logic between, its capture registers,
  with the block's widths and parameter values. Compile it alone and A/B
  rewrites of it. `boson-diagnose`'s
  [minimal repro](../../boson-diagnose/references/minimal-repro.md) has the
  method, including how to tell an RTL problem from a boson one.
- **One submodule at a time.** Compile the submodule as the top
  (`compile ... -top <submodule>`) with the parameter values the block
  instantiates it with (`help compile` for overrides), and run your other
  tools on it alone too: lint, the formal proof and the co-simulation
  against the original submodule. A proof that times out on the block
  often finishes on one submodule.

## Make the local score mean something

- **Cut where the path is whole.** The piece must hold the path from its
  launch register to its capture register. A path that enters or leaves
  through the piece's ports is cut in the local run and gets a budget it
  does not have in the block: go one level up, or to a repro of the cone.
- **Give the piece the block's budget.** Use the block's clock period and
  libraries, and the same flow (effort and steps). Write a scratch SDC for
  the piece: where its neighbours in the block are registers, put
  registers on the ports of a wrapper; otherwise set the port delays from
  the block's `report_timing` paths through the piece's pins. An input
  delay is the arrival at the input pin. An output delay is what the block
  still needs after the output pin: the period minus the required time
  there, not the arrival. This scratch SDC is yours to edit. The block's
  frozen SDC is not.
- **Check that the local baseline reproduces the block's path** before
  trying rewrites: the same start and end, a similar depth and slack. If
  the piece meets timing alone while the path fails in the block, the
  local run is missing budget and cannot rank rewrites. Fix the boundary
  or the port delays first.
- **Work on the piece that limits the block.** Read the block's worst
  paths first. A win in a piece that does not hold them leaves the block's
  timing where it was.
- Use the session you already have: the libraries stay loaded. The piece
  and the block have different constraints, so start each compile of
  either with `reset_design` and pass its SDC with `-sdc`
  ([evolve.md](evolve.md), "Keep one boson session for the whole loop").

## Bring it back

- Local runs are scratch. They are not ledger rows, and in evolve mode
  they count against the wall-clock cap, not the scored evaluations. Say
  in the report how many you ran and on which piece.
- Port the winning rewrite into the block as one change. In evolve mode
  it passes the full gate against the original block before it is scored.
  A repro is a copy of the logic, so nothing proven on the repro carries
  over. A submodule proven equivalent at its own ports is a sound first
  filter, not the block's verdict.
- Score the block in its frozen flow. Only that number counts. Expect it
  to differ from the local one: the block optimises across the piece's
  boundary, the worst path may now be somewhere else, and any logic change
  moves area and slack elsewhere in the block a little. Area gains found
  locally usually carry over. Timing gains carry over only when the local
  budget was right.
- If the local win does not show at block scale, keep the finding in the
  note and revert, as for any candidate. Do not tune the local setup until
  the two agree.
- Then continue at block scale: re-read the block's worst paths. When they
  have moved to another piece, that piece is the next one to cut out.
