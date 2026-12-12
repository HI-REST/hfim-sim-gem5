# D1 single-run images: cache campaigns judged by the result in memory

hfim-sim-gem5 23.3.0, with hfim (core) on branch `d1/single-run-cache`.

## What this is for

A single-run image runs the protected kernel once and prints nothing:

```c
int main(void) { init(); fim_init(); test(); fim_exit(0); }
```

On QEMU, HFIM judges such an image by the bytes of its result variables
(`observable_outputs`) when the program reaches `fim_exit`, compared with
the golden, and by the code the program passes to `fim_exit` (1 = the
benchmark's own detection, `benchmark_detected`). The full-system D1 board
(`gem5_platform: d1`) judged a run only by UART lines until now, so these
images could not run on it: nothing stopped the run and nothing was
compared.

With 23.3.0 the D1 board runs them with the same verdicts as QEMU, so the
same ELF (linked at the D1 DDR base, 0x40000000) can be faulted in the
C906 L1D and L1I under the same `sampling:` stop rule as the QEMU zones.

## Run shape

Campaign settings (the campaign's `gem5_args`):

```yaml
gem5_args:
  - --checkpoint-symbol=fim_init
  - --stop-at-fim-exit
observable_outputs: {comparison: exact, variables: [{name: result, type: "int64_t[4096]"}]}
hang_icount_factor: 3.0
```

1. Golden stage 1 boots the image and checkpoints at the first commit of
   `fim_init` (the existing `--checkpoint-symbol` mechanism).
2. Golden stage 2 and every injection restore that checkpoint. Because
   `fim_init` committed before the checkpoint, the window opens at
   instruction 0 of the restored run (`window_open_at_start`, set when the
   checkpoint symbol is the window start), so `fim_init_icount = 0`.
3. The run stops at the first commit of `fim_exit` (`exit_at_pc`), with
   cause `fim_exit`. The window is therefore `[0, fim_exit_icount)` of the
   restored run, the same clock for the golden and the injections.
4. At that stop the state dump carries:
   - `variables`: the bytes of each observable variable;
   - `fim_exit_a0`: a0 at the first commit of `fim_exit`, the exit code;
   - `cache_fault`: for an in-place cache flip, whether the flipped bit is
     still in the array and whether its line is dirty (below).

The golden fails when it does not reach `fim_exit`.

## Reading the result through the cache

The C906 L1D is write-back. At `fim_exit` part of `result` lives only in
dirty L1D lines; memory holds stale bytes there. A plain DRAM read would
miss both the program's correct result and a flip in such a line.

In full-system mode the dump reads each variable with a functional access
through the CPU's own data port (`PortProxy(tc)`), which enters the L1D:
a line the L1D holds answers with its bytes (dirty or clean), memory
answers for the rest. That is what a load from the program would return
at that point. SE runs keep the translating proxy they had.

Consequences:

- A flip in a dirty line of `result` that the program does not overwrite
  is an SDC (the program's view of its result is wrong; a writeback would
  carry it to memory).
- A flip in a clean line of `result` still in the L1D is an SDC too: a
  load of that element at `fim_exit` returns the flipped value. Memory
  holds the right bytes, and an eviction before any read would drop the
  flip; HFIM counts what the program would read, as a QEMU memory read at
  `fim_exit` does.
- A flip that left the L1D in a dirty writeback is in memory, and the read
  sees it there.

## Verdicts

| Run ends with | Outcome |
|---|---|
| `fim_exit`, a0 = 1 | detected |
| `fim_exit`, a0 = 0, result = golden | masked (or latent, below) |
| `fim_exit`, a0 = 0, result differs | sdc |
| `fim_exit`, a0 > 1 | crash |
| `--max-insts` (hang_icount_factor x golden window) | timeout |
| no instruction committed for 1 ms of simulated time | timeout |
| `--max-ticks` | timeout |
| wall-clock timeout (`timeout: auto`) | timeout |
| any other end before fim_exit (printed `abort (<cause>)`) | crash |
| gem5 abort (panic/fatal) | crash |
| a timeout before the fault was written (no injection report) | infrastructure_failure |

A run that does not end at `fim_exit` is never compared with the golden:
gem5 exits 0 and writes its stats after a limit, so before 23.3.0 such a
run could reach the output compare and read as masked or SDC. A timeout
that hit before the fault landed measured nothing about the fault, so it
is an infrastructure failure, which the sampling rule leaves out of n.

The 1 ms stall rule exists because these images set no `mtvec`: a trap
jumps to address 0, nothing answers there, the fetch faults again, and the
core never commits another instruction, so the instruction budget alone
would never end the run. QEMU's runs of the same images end such a trap as
a timeout too (no crash rows in campaign-20261209-v1182), so the classes
match.

The exit code is read after the first instruction of `fim_exit` commits.
HFIM's `fim_exit` starts with `bnez a0` (it branches on the code), which
leaves a0 unchanged; a platform whose `fim_exit` overwrote a0 in its first
instruction would need the probe moved.

## Latent faults

A cache flip can still sit in the array at `fim_exit`, never overwritten
and never evicted, while the result is right. The dump's `cache_fault`
block says so (`resident`: same line, same tag, the flipped byte unchanged
since the flip; `dirty`: the line's dirty bit at that point).

The core turns a **masked** row whose flip is resident into
`latent_dirty` (dirty line: a later writeback would carry the flip to
memory, e.g. into an input array the board image reuses on its next run)
or `latent_clean` (clean line: an eviction drops it). An `sdc`, `detected`,
`timeout` or `crash` row is never changed.

The SDC rate does not change: `latent_*` rows are silicon outcomes, so they
stay in the denominator, and they were never SDCs. Only the masked count
splits into masked + latent_clean + latent_dirty. To compare with QEMU,
add the three. A rule with `outcome: failure` (valid - masked) would count
latent rows as failures; these campaigns use `outcome: sdc`.

`resident` does not mean "never read": a flip can be read, have no effect
on the result, and still be in the array. It means the fault is still
present in the cache when the run ends.

## Campaign shape (one image)

`base.yaml` (common, not a campaign):

```yaml
benchmark: COAST_mmult_64_TMR
elf_path: benchmarks/COAST_mmult_64_TMR/build/COAST_mmult_64_TMR_riscv64.elf
simulator_backend: gem5
gem5_platform: d1
gem5_args:
  - --checkpoint-symbol=fim_init
  - --stop-at-fim-exit
observable_outputs: {"comparison": "exact", "variables": [{"name": "result", "type": "int64_t[4096]"}]}
fault_model: single_bit_flip
injection_mode: icount
hang_icount_factor: 3.0
timeout: auto
num_workers: 2
output_dir: results
```

`cache_l1d.yaml` (and `cache_l1i.yaml` with `cache_l1i` and its own seed):

```yaml
include: base.yaml
campaign_name: COAST_mmult_64_TMR-cache_l1d
seed: 202612121
target_types: [cache_l1d]
num_injections: 9604
sampling: {margin: 0.01, confidence: 0.95, outcome: sdc, min_injections: 300, batch: 200, interval: wilson}
```

Each cache is its own campaign and stops on its own; `hfim sampling
combine` reads each one's results as for a QEMU zone.

## Changes

hfim-sim-gem5 23.3.0:

- `FIMController`: `window_open_at_start`; a0 recorded at the first commit
  of `fim_exit` (`fim_exit_a0` in the dump); the in-place cache flip kept
  so the dump can report `cache_fault`; observable variables read through
  the CPU's data port in full-system mode.
- `d1_board.run(progress=...)`: the 1 ms stall rule; the exit causes are
  `fim_exit`, `max_insts` (the max-instruction exit and the stall),
  `max_ticks`, and with `--stop-at-fim-exit` any other end is printed as
  `abort (<cause>)`.
- `fim_golden_d1.py` / `fim_inject_d1.py`: `--stop-at-fim-exit`, which
  admits `--observable-vars` (refused before) and wires the above.
  Without it nothing changes: UART-compared D1 campaigns run as before.
- The D1 scripts end through `d1_board.fail(message)`, which prints the
  message and exits with status 1. gem5 casts the code of a `SystemExit`
  to an int: a `SystemExit` with a string aborted gem5 on a pybind11
  `cast_error` and lost the message (the error the first feasibility
  attempts reported).

hfim (core):

- `gem5_controller.run_injection`: the exit cause is read from gem5's
  stdout when the UART text names none; a run that ended at `fim_exit`
  takes its exit code from `fim_exit_a0` (a0 > 1 is a crash); with an
  instruction budget, `max_insts` is a timeout.
- `hang_icount_factor` reaches gem5 (`--max-insts`) through
  `Gem5SimulatorController.set_instruction_budget`, on the sequential and
  the parallel paths, for a full-system platform. It was documented for
  gem5 but never passed. The SE `fim_inject.py` has no `--max-insts`, so
  an SE campaign still runs without the cutoff (open).
- The exit causes `max_insts` and `max_ticks` are timeouts; a timeout with
  no injection report is an infrastructure failure.
- `gem5_producers.parse_resident_cache_fault` and
  `classifier.override_outcome_for_resident_cache_fault`, applied with the
  other outcome overrides (also by the sampling stop check), only for a
  full-system platform's cache target.

## Open points

- With the checkpoint at `fim_init`, the golden's `fim_init_icount` is 0,
  so the core draws the fault instant through its fallback, the golden's
  `total_instructions`: the same window, `[0, fim_exit_icount]`. The log
  line of that fallback says the markers are absent, which is wrong for
  this case.

- The hang budget counts committed instructions from the checkpoint, as
  the golden's window does. A timeout on gem5 and on QEMU are the same
  class, not the same instant: QEMU cuts by its icount, gem5 by commits.
- MinorCPU timing and the L1 geometry decide which lines are resident and
  dirty at an instant; QEMU has no cache, so the cache campaigns have no
  QEMU counterpart to agree with. What must agree is the no-fault golden:
  its `result` equals `expected-result.json`.
