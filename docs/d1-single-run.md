# D1 single-run images: cache campaigns judged by the result in memory

hfim-sim-gem5 23.5.0, with hfim (core) on branch `d1/single-run-cache`.
This work was numbered 23.3.0 until main released 23.4.0 (`--fault-size`)
first; the validation records below keep the image tags they ran with.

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

With 23.5.0 the D1 board runs them with the same verdicts as QEMU, so the
same ELF (linked at the D1 DDR base, 0x40000000) can be faulted in the
C906 L1D and L1I under the same `sampling:` stop rule as the QEMU zones.

## Run shape

Campaign settings (the campaign's `gem5_args`):

```yaml
gem5_args:
  - --stop-at-fim-exit
observable_outputs: {comparison: exact, variables: [{name: result, type: "int64_t[4096]"}]}
hang_icount_factor: 3.0
```

No `--checkpoint-symbol`: the golden and every injection boot the image
from reset (next section says why).

1. The run counts committed instructions from reset. The window opens at
   the first commit of `fim_init` (`fim_init_icount`, from the PC probe)
   and the core draws the fault instant in `[fim_init_icount,
   fim_exit_icount]`, the same clock for the golden and the injections.
2. The run stops at the first commit of `fim_exit` (`exit_at_pc`), with
   cause `fim_exit`.
3. At that stop the state dump carries:
   - `variables`: the bytes of each observable variable;
   - `fim_exit_a0`: a0 at the first commit of `fim_exit`, the exit code;
   - `cache_fault`: for an in-place cache flip, whether the flipped bit is
     still in the array and whether its line is dirty (below).

### Why no checkpoint at fim_init

gem5's classic caches keep no lines in a checkpoint: `m5.checkpoint()`
writes the dirty lines back to memory and serializes none, so a run
restored from it starts with empty L1 caches and every byte written before
the checkpoint clean in memory. On the board, at `fim_init` the L1D holds
what `init()` (and the `.bss` clearing before `main`) just wrote, dirty,
and the L1I holds the code. A checkpoint at `fim_init` therefore faults a
cache the board never has. Measured on COAST_mmult_64_TMR at the first
call after `fim_init` (`tools/cache_at_window.sh` in the validation
workspace):

| path | dirty L1D lines |
|---|---|
| boot from reset (what the campaign runs) | 503 |
| restore of a checkpoint at `_start` | 503 (374 the same blocks with the same data; 129 other matrix lines, kept by FIFO replacement after the restore shifted the timing) |
| restore of a checkpoint at `fim_init` | 1 |

A checkpoint before `init()` keeps the dirty-line count but not the exact
lines, because the restore drains the pipeline and the miss order shifts.
Booting from reset costs the instructions before the window on every
injection (316,776 of 6,211,680 for COAST_mmult_64_TMR, about 5%), so it
is the exact option at little cost. `--checkpoint-symbol` stays for UART
campaigns and register faults, where the cache state does not decide the
outcome; with it a full-system golden still requires the checkpoint.

A fork-based path (one parent runs to each sorted instant and
`m5.fork()`s the injection) would skip the shared prefix but not keep the
state: `m5.fork()` drains the pipeline first, and the D1 register and
cache probes show that a drain at the injection instant changes what the
next load sees. 23.5.0 runs every injection uninterrupted from reset, the
same path as the golden.

The golden fails when it does not reach `fim_exit`.

## Reading the result through the cache

The C906 L1D is write-back. At `fim_exit` part of `result` lives only in
dirty L1D lines; memory holds stale bytes there. A plain DRAM read would
miss both the program's correct result and a flip in such a line.

In full-system mode the dump reads each variable as a load would at that
point: the L1D's valid lines answer with their own bytes, dirty or clean,
and memory answers for the rest. A functional access through the CPU's
data port (`PortProxy(tc)`) alone is not that: gem5 answers it from a
dirty line, but forwards it past a clean line and the memory overwrites
the bytes, so an upset in a clean resident line would read as the golden
value. The dump therefore reads functionally first and then takes every
byte the L1D holds in a valid line from the line itself
(`FIMController.observe_cache`, set to the L1D by the D1 scripts). A
board built with `--no-caches` has no L1D: memory holds every byte, and
`observe_cache` keeps its default, no cache (`d1_run_args.arm_single_run`
arms the stop the same way in both scripts). SE runs keep the translating
proxy they had.

The dump is taken at the first commit of `fim_exit`, inside the commit
group: `exitSimLoopNow` only queues the exit, and the 2-wide MinorCPU can
retire one more instruction before it ends the run. That commit latches
the window shut: no fault lands after it, and a later commit cannot change
what was read. A store that committed before `fim_exit` but still waits in
MinorCPU's store buffer is not in the L1D yet and is not seen; the golden
reads the same way, so this only hides a flip in such a store's data.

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
| `--stop-after-lines` before fim_exit (printed `max_uart_lines`; the scripts refuse the two flags together) | timeout |
| any other end before fim_exit (printed `abort (<cause>)`) | crash |
| after the fault, MinorCPU `fatal: Received error response packet` or the cache assertion `!is_error` (an access nothing answers) | timeout |
| any other gem5 abort (panic/fatal) | crash |
| a timeout before the fault was written (no injection report) | infrastructure_failure |

A run that does not end at `fim_exit` is never compared with the golden:
gem5 exits 0 and writes its stats after a limit, so before 23.5.0 such a
run could reach the output compare and read as masked or SDC. A timeout
that hit before the fault landed measured nothing about the fault, so it
is an infrastructure failure, which the sampling rule leaves out of n.

The 1 ms stall rule exists because these images set no `mtvec`: a trap
jumps to address 0, nothing answers there, the fetch faults again, and the
core never commits another instruction, so the instruction budget alone
would never end the run. QEMU's runs of the same images end such a trap as
a timeout too (no crash rows in campaign-20261209-v1182), so the classes
match. A load or store to an address nothing answers is the same access
fault on the board, but MinorCPU ends gem5 with a fatal instead of taking
the trap; the core (hfim, gem5_controller) counts that end as a timeout on
a full-system platform, and only when the fault was already written. SE
runs keep it a crash.

The exit code is read after the first instruction of `fim_exit` commits.
HFIM's `fim_exit` starts with `bnez a0` (it branches on the code), which
leaves a0 unchanged; a platform whose `fim_exit` overwrote a0 in its first
instruction would need the probe moved.

## Latent faults

A cache flip can still sit in the array at `fim_exit`, never overwritten
and never evicted, while the result is right. The dump's `cache_fault`
block says so (`resident`: same line, same tag, the flipped byte unchanged
since the flip; `dirty`: the line's dirty bit at that point).

`resident` also needs evidence that nothing wrote the line after the flip.
A store of the very value the flip left would leave the byte unchanged, so
the final byte alone cannot tell. FIMController listens to the target
cache's `Data Update` probe once the flip is written; any update of that
line (a store anywhere in it, an atomic, a refill, an invalidation) sets
`line_written`, and a written line is never resident. A `--poke` into the
line counts as a write too: it is a functional write, which changes the
block without that probe, so `applyPoke` reports its byte range itself.
The rule errs toward
masked: a store to another byte of the same line also ends the latent
class, as the cache ECC write-scrub does. hfim-core counts a dump without
`line_written` as no evidence.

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

A flip in a dirty line that is evicted before `fim_exit` is written back
to memory. Its row is `resident: false` and stays `masked` when the result
is right, although the wrong byte may now sit in memory (latent one level
down). A `latent_memory` outcome would need FIMController to follow the
writeback of the flipped line and read the memory byte at `fim_exit`; it
is not part of 23.5.0. The SDC rate is not affected: an observable byte is
read through the L1D, so a written-back flip in `result` is an SDC.

## Campaign shape (one image)

`base.yaml` (common, not a campaign):

```yaml
benchmark: COAST_mmult_64_TMR
elf_path: benchmarks/COAST_mmult_64_TMR/build/COAST_mmult_64_TMR_riscv64.elf
simulator_backend: gem5
gem5_platform: d1
gem5_args:
  - --stop-at-fim-exit
observable_outputs: {"comparison": "exact", "variables": [{"name": "result", "type": "int64_t[4096]"}]}
fault_model: single_bit_flip
injection_mode: timer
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

hfim-sim-gem5 23.5.0:

- SE scripts (`fim_system.benchmark_process`, used by `fim_golden.py`,
  `fim_inject.py` and `fim_inject_ruby.py`): with `--guest-output` the
  program's stdout and stderr go to `guest_stdout.txt` and
  `guest_stderr.txt` in the outdir, so hfim compares an SE run's output
  without gem5's own lines. The manifest declares the option and the
  files as `guest_output`, and a core passes the option only when it
  reads them. Without the option the program writes into gem5's console
  (`Process.output` is `cout`), as in 23.4.0, so a released core that
  predates the option gets the output it always got.
- `FIMController`: `window_open_at_start`; a0 recorded at the first commit
  of `fim_exit` (`fim_exit_a0` in the dump); the in-place cache flip kept
  so the dump can report `cache_fault`; observable variables read through
  the CPU's data port in full-system mode.
- `d1_board.run(progress=...)`: the 1 ms stall rule; the exit causes are
  `fim_exit`, `max_insts` (the max-instruction exit and the stall),
  `max_ticks`, and with `--stop-at-fim-exit` any other end is printed as
  `abort (<cause>)`.
- `fim_golden_d1.py`: stage 1 compares the run's cause with the renamed
  `fim_exit` cause (it compared with `fim_exit_at_pc`, so a golden with
  `--checkpoint-symbol` never got past stage 1 once `run()` renamed it).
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
- A full-system campaign without `--checkpoint-symbol` boots every
  injection from reset; the checkpoint is required only when the campaign
  asks for one.
- `gem5_producers.parse_resident_cache_fault` and
  `classifier.override_outcome_for_resident_cache_fault`, applied with the
  other outcome overrides (also by the sampling stop check), only for a
  full-system platform's cache target.

## Validation (12 Dec 2026)

Server workspace `~/cna-sizes-20261209/single-run-20261209/gem5-d1-single-run-20261212`,
image `hfim-sim-gem5:23.3.0` (local build), core branch `d1/single-run-cache`,
100 injections per campaign (`val_cache_l1*.yaml`: the full rule with the
cap and `min_injections` at 100, so each stops at `cap_reached`), 2 workers,
`nice 19`. Classes as recorded at run time; "now" applies the final rule
that counts an error-response abort after the fault as a timeout.

Goldens (boot from reset): both images reach `fim_exit` with a0 = 0 and
`result` equal to `expected-result.json` (4096 int64). Windows:
TMR `[316776, 6211680]`, DWR `[217739, 4220082]`.

| run | masked | latent_clean | sdc | detected | crash | timeout | s/inj |
|---|---|---|---|---|---|---|---|
| TMR L1D, fim_init checkpoint | 98 | 0 | 2 | 0 | 0 | 0 | 24.0 |
| TMR L1I, fim_init checkpoint | 0 | 83 | 8 | 0 | 9 (now 1 + 8 timeout) | 0 | 21.4 |
| TMR L1D, from reset | 96 | 2 | 2 | 0 | 0 | 0 | 26.7 |
| TMR L1I, from reset | 0 | 90 | 3 | 0 | 4 (now 0) | 3 (now 7) | 29.5 |
| DWR L1D, from reset | 92 | 0 | 1 | 7 | 0 | 0 | 21.9 |
| DWR L1I, from reset | 0 | 92 | 2 | 4 | 1 (now 0) | 1 (now 2) | 22.1 |

s/inj is the wall time of one run with 2 in parallel on a host at load 50
to 70 of 64 cores. `hfim sampling combine` on the L1D + L1I pair from
reset: TMR SDC 2.5% [1.1, 5.7], DWR 1.5% [0.5, 4.3] (Wilson, zones weighted
by size).

Checks:
- A flip in a dirty `result` line is an SDC: TMR L1D from reset rows 19
  and 25 (`result[1437]`, `result[3567]`), DWR L1D row 30 (`result[3707]`,
  bit 40), all dirty at the injection.
- Equivalence with a continuous run: the campaign's own injection command
  with the fault moved past the window ends at the golden's tick
  (73075307000), instruction counts, a0 and `result` bytes
  (`tools/noop_vs_golden.sh`). The fault is written from the C++ commit
  probe; no drain, fork or checkpoint lies between reset and the instant.
- The L1 at the window: 503 dirty L1D lines from reset, 1 after the
  fim_init restore (`tools/cache_at_window.sh`). Paired on the same faults
  (same seed, instant offset 316776 on all 100), TMR L1D outcomes differ in
  4 of 100 and L1I in 25 of 100; the restored L1D held as few as 89 valid
  lines, the L1D from reset always 512.
- The parallel path forwards the cell: the worker commands carry
  `--cache-byte` and `--cache-valid-pick`.
- Timeouts from reset are hangs: the three TMR L1I wall-cap timeouts were
  still committing at 1.5x to 2.7x the golden's simulated time.

### Round 2 (12 Dec 2026, review fixes)

Image `hfim-sim-gem5:23.3.0` rebuilt from the round-2 sources (the
round-1 image is kept as `23.3.0-r1`), core branch at its round-2 head.
The new image made new goldens; the TMR golden's dump is taken at the
`fim_exit` commit (`total_committed_insts` = `fim_exit_icount` = 6211680,
while the CPU retires 6211681 before the exit event ends the run), with
the same window, a0 = 0 and `result`.

Window latch (`tools/past_exit_probe.sh`, TMR, the campaign's injection
command with the fault moved): armed at `fim_exit_icount` + 1 or + 2, no
fault is written and the run ends at `fim_exit` with the golden's
`result`; armed at `fim_exit_icount` itself, the fault is written.

50 flips per cell, the round-1 seeds, so every row has the round-1 row's
instant and cell (`r2_cache_l1*.yaml`, `tools/r2_compare.py`). Outcomes of
the same 50 rows, round 1 under the final rule vs round 2:

| cell | round 1 | round 2 |
|---|---|---|
| TMR L1D | 46 masked, 2 latent_clean, 2 sdc | 48 masked, 2 sdc |
| TMR L1I | 46 latent_clean, 1 sdc, 3 timeout | 46 latent_clean, 1 sdc, 3 timeout |
| DWR L1D | 45 masked, 1 sdc, 4 detected | 45 masked, 1 sdc, 4 detected |
| DWR L1I | 43 latent_clean, 2 sdc, 3 detected, 2 timeout | 43 latent_clean, 2 sdc, 3 detected, 2 timeout |

The two TMR L1D rows that leave latent_clean (15, 27) had their line
written after the flip (`line_written`), so they are masked under the
write rule. No other outcome changed: the load-like read and the latch
moved no row of these 200. Three rows round 1 recorded as crash at run
time (error-response aborts) are timeouts in both columns.

### Round 3 (12 Dec 2026, review fixes)

- A `--poke` whose bytes touch the flipped line sets `line_written`
  (`FIMController::noteWriteToFaultLine`, shared with the Data Update
  listener). A poke of the flipped value left the flip reported resident.
- `--no-caches` with `--stop-at-fim-exit` set `observe_cache` to `None`,
  which gem5 refuses as a cache parameter at startup.
- The scripts print `FIM_EXIT_CAUSE` through `d1_board.report_exit`, which
  flushes it: gem5's stdout is a file and block buffered, and a teardown
  that fails after the run lost the line. hfim-core also reads the state
  dump's exit record when the line is missing.

Spot check on the rebased package (23.5.0, with `--fault-size` from
23.4.0; image `hfim-sim-gem5:23.5.0` built locally): 20 flips per cell,
the round-1 seeds, `r3_cache_l1*.yaml`. The new goldens equal the round-2
ones (window 316776 to 6211680 for TMR, 217739 to 4220082 for DWR, a0 = 0,
the same `result`). The 80 rows have the round-2 rows' instant, target and
bit (the comparison does not check the cache set, way or byte), and no
outcome changed:

| cell | round 2 and round 3 |
|---|---|
| TMR L1D | 19 masked, 1 sdc |
| TMR L1I | 18 latent_clean, 1 sdc, 1 timeout |
| DWR L1D | 18 masked, 2 detected |
| DWR L1I | 16 latent_clean, 1 sdc, 1 detected, 2 timeout |

## Open points

- With `--checkpoint-symbol` at the window start (`fim_init`), the
  golden's `fim_init_icount` is 0 and the core draws the instant through
  its fallback, `[0, total_instructions]`: the same window, but its log
  line says the markers are absent. The boot-from-reset shape above does
  not take this path.
- The hang budget (`hang_icount_factor` x the golden's
  `total_instructions`) counts committed instructions from the start of the
  run, from reset here. A timeout on gem5 and on QEMU are the same class,
  not the same instant: QEMU cuts by its icount, gem5 by commits.
- MinorCPU runs with its defaults (2-wide, early memory issue); the C906
  is single-issue in order. Architectural outcomes do not depend on it,
  but the cache contents at an instant do (miss order, replacement).
- MinorCPU timing and the L1 geometry decide which lines are resident and
  dirty at an instant; QEMU has no cache, so the cache campaigns have no
  QEMU counterpart to agree with. What must agree is the no-fault golden:
  its `result` equals `expected-result.json`.
