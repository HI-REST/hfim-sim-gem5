# D1 single-run images: cache campaigns judged by the result in memory

The hfim-sim-gem5 23.6.0 candidate adds [opt-in C906 timing](#c906-timing-opt-in)
to the D1 board. A [copyable HFIM example](../integration/examples/d1-c906/README.md)
shows how to select the CPU, AXI port and DDR3 memory. Without those
options the D1 keeps the 23.5.0 defaults of generic MinorCPU at 1 GHz,
L1s on the memory bus and gem5's DDR3_1600_8x8. In a single run, MinorCPU, generic
or C906, now also supplies committed stores still waiting in its store
buffer when the result is read at `fim_exit`
([Reading the result through the cache](#reading-the-result-through-the-cache)).
Results can therefore differ from 23.5.0 even on the generic machine.
Rebuild D1 goldens, collect fresh cache results and keep earlier D1
results separate. The original single-run support shipped in 23.5.0. Its
validation records retain their original development tags.

hfim-sim-gem5 23.7.0 changes what C906MinorCPU does with an access that
nothing answers ([Verdicts](#verdicts)). A fetch raises the instruction
access fault. A load or a store, and an L1 fill that meets a snoop the
cache cannot retire, stop gem5 with exit status 86, which hfim 1.19.4 leaves out of the rates. Cache results on
C906MinorCPU therefore differ from 23.6.0: measure both L1 targets afresh
and keep earlier results separate.

hfim-sim-gem5 23.8.0 models the data side of that on C906MinorCPU, as
the OpenC906 RTL does it ([Verdicts](#verdicts)). A read that gets an
error response gives all ones and traps late with the load access
fault. A store that gets one is dropped. The runs that 23.7.0 stopped
for these two reasons now run on and get an outcome. Every other row is
unchanged, so 23.7.0 results stay valid for the rows that were not
left out.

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

Since 23.5.0 the D1 board supports this run shape. Link the ELF at the
D1 DDR base (0x40000000). Both L1 targets support the same `sampling:`
stop rule as the QEMU zones. Check the complete fault-free result against
an independent reference before trusting its use as a golden.

## C906 timing (opt-in)

### Selecting the machine

`integration/configs/d1_board.py` selects the core, CPU clock, AXI port
and memory independently. Each defaults to its 23.5.0 configuration.

| Part | Option | Without it | Accepted | Nezha calibration |
|---|---|---|---|---|
| core | `--cpu-type=C906MinorCPU` | `MinorCPU`, `minor`, `minorcpu` and no `--cpu-type` build gem5's generic MinorCPU | `C906MinorCPU` in any case | `C906MinorCPU` |
| CPU clock | `--cpu-clock` | 1GHz, for every CPU | a frequency, a period or ticks (`992t`) | `1008MHz` |
| AXI port | `--axi-divider` | the L1s use the memory bus | 1 to 4, needs the L1s | `2` |
| DDR3 | `--dram-bus-clock` | all four absent: DDR3_1600_8x8 in the 100MHz system clock domain | a clock no faster than the DDR clock | `396MHz` |
| | `--dram-ranks` | | 1 or 2 | `2` |
| | `--dram-device-width` | | 8 or 16 | `16` |
| | `--dram-tck` | | 937ps to 2500ps, or the DDR clock | `1263ps` |

`C906MinorCPU` selects the C906 pipeline, decoder and L1 timing only.
It sets no clock, port or memory value. Its L1 timing applies to the
L1I and L1D whatever sits below them: two L1I MSHRs and four write
buffers, eight L1D MSHRs, zero L1D tag and data cycles and the L1D
crossbar shared with the page walkers. The L1D line-fill interlock of
the C906 is modelled only at 32kB, 4-way and 64-byte lines. Other
geometries keep gem5's miss handling. The other CPUs and the SE and Ruby
scripts do not read these settings.

The D1 model fixes the AXI port at 128 bits (a gem5 crossbar 16 bytes
wide that returns a bus error for unmapped addresses) and the DDR3
interface at 16 bits. A rank is therefore one x16
device or two x8 devices. The row buffer is the DDR3 page of the device,
2 KiB for x16 and 1 KiB for x8. The memory bus and the controller share
`--dram-bus-clock`. `--dram-tck` scales the cycle counts of gem5's
DDR3-1600 model: tBURST is 4 tCK, tCL, tRCD and tRP are 11 tCK, tRTW and
tCS are 2 tCK. The other DDR3_1600_8x8 timings keep their nanoseconds
(tRAS, tWR, tRTP, tRRD, tXAW, tRFC, tREFI, tWTR and the power-down
times), with 8 banks and 512 MiB devices. `--mem-size` stays the mapped
extent. gem5 warns when it differs from the DRAM capacity, which is
ranks x devices per rank x 512 MiB. The four `--dram-*` options describe
one channel, so give all four or none.

The builder checks the timing options before creating the system. An unknown CPU,
an unreadable clock or time, a divider outside 1 to 4, a divider
without the L1s, an incomplete set of `--dram-*` options, a rank count
or device width the D1 cannot take, a tCK outside DDR3 or a memory bus
faster than the DDR clock stops the script with status 1 and names the
option. The accepted ranges describe the model. Board timing was
measured only for the Nezha settings in the table.

A run that selects `C906MinorCPU` prints one line on gem5's stdout
(`gem5_stdout.log` under HFIM). It says either that the run is the
calibrated Nezha D1 machine or which settings differ from it, such as
the clock, an L1 geometry, `--no-prefetch`, `--no-caches`, the TLB
entries, the RTC, the port or each DRAM value. A geometry that switches
the line-fill interlock off is named too. A generic CPU with port or
DRAM options prints what those options built. A machine 23.5.0 also
built prints nothing. Values compare as gem5 reads them, so `1.008GHz`
equals `1008MHz` and `792MHz` equals `1263ps` as a tCK.

#### The calibrated Nezha machine in HFIM

HFIM passes `cpu.model` as `--cpu-type` and `cpu.clock` as `--cpu-clock`.
The [board file](../integration/examples/d1-c906/board.yaml) supplies both.

```yaml
cpu:
  model: C906MinorCPU
  clock: 1008MHz
cache:
  line_size: 64
  l1i: {size: 32kB, assoc: 2}
  l1d: {size: 32kB, assoc: 4}
  l2: {enabled: false}
memory:
  size: 256MB
```

For a single-run image, include the [single-run settings](../integration/examples/d1-c906/campaigns/_timing-single-run.yaml)
from your campaign. HFIM resolves the two example includes to the following settings.

```yaml
simulator_backend: gem5
gem5_platform: d1
gem5_args:
  - --axi-divider=2
  - --dram-bus-clock=396MHz
  - --dram-ranks=2
  - --dram-device-width=16
  - --dram-tck=1263ps
  - --stop-at-fim-exit
```

An included file fills a setting whole and never merges lists. A
campaign that states its own `gem5_args` therefore replaces this list and
must repeat the five board options. Without them the run prints that it
is not the calibrated machine. The golden and every injection receive
the same `gem5_args`, so they build the same machine.

### How the C906 core is modelled

C906MinorCPU configures gem5's MinorCPU for one instruction per cycle
at decode, issue and commit. Fetch transfers an aligned four-byte word
that can contain compressed instructions.

L1I adds one tag and data cycle. On the L1D hit path, address generation
and response queues already consume the interval up to the second CPU
edge. The D-cache adds zero tag and data cycles and one response cycle
on a miss. These are gem5 parameters. A dependent load still takes time.
The branch predictor and memory controller approximate the hardware.

A redirect with ready operands reaches fetch on the execution edge.
A branch waiting for a just-loaded value can resolve one cycle later.
An instruction that straddles two fetch words may require another fetch.
The early target table predicts a word. The decoded branch still checks
the prediction against its actual target and direction.

A scalar load can start when its address is ready. Using the value in
another address or in ordinary arithmetic waits for the load result.
Independent reads can overlap. A cold machine-mode page lookup, a full
queue or a shared L1D port can delay a request. The page timing model
leaves address translation and access checks to the RISC-V MMU.
Supervisor-mode page walks use gem5's regular translation path.

The [OpenC906 decoder](https://github.com/XUANTIE-RV/openc906/blob/b0c06eb1f8b3bae663bd8b87eac89ff48e68a57f/C906_RTL_FACTORY/gen_rtl/idu/rtl/aq_idu_id_decd.v#L937-L954)
rejects floating-point operations when `mstatus.FS` is off. MinorCPU
reports the exception at execution. The C906MinorCPU memory pipeline
keeps a following load behind that operation so a discarded read cannot
fill L1D. With floating point enabled this dependency is absent.

The C906MinorCPU decoder sets `c906_split_pairs`. As in the
[OpenC906 decoder](https://github.com/XUANTIE-RV/openc906/blob/b0c06eb1f8b3bae663bd8b87eac89ff48e68a57f/C906_RTL_FACTORY/gen_rtl/idu/rtl/aq_idu_id_split.v#L150-L257),
one XTheadMemPair instruction sends two scalar accesses through the
load/store queue. The instruction counter advances once. A change to
an instruction bit can make both destinations name the same register.
In the RTL test the second value wins and execution continues. A first
write to the address register can change the second address. The
[extension specification](https://github.com/XUANTIE-RV/thead-extension-spec/blob/master/xtheadmempair/ldd.adoc)
reserves these encodings. Their behavior on physical silicon remains
unmeasured. MinorCPU, the other CPUs and the other RISC-V boards keep the
original decoder, including its illegal-instruction response for
overlapping load operands.

Run `python3 integration/tests/d1_single_run/verify_c906_timing.py m5out/config.ini`
to check that a run instantiated the calibrated Nezha machine. The
[paired OpenC906 tests](../integration/tests/d1_single_run/timing/README.md)
check redirect gaps, load dependencies, concurrent fills and retirement
order. Compare whole programs separately against the board, using the
same executable, timer boundaries and warm-up. These timing checks
alone cannot determine the cache contents at each instruction or the
probability of a wrong result.

`integration/tests/d1_single_run/test_d1_board.py` checks the builder
without gem5. It compares the machines it builds with machines recorded
from the released 23.5.0 builder and from the builder of the fs23
measurements, checks that each option group changes only its own part,
checks every diagnostic and refused value, and with `HFIM_C906_PROBES`
set replays the fs23 runs against their `config.ini`.

To reproduce the test fixture, supply both archived builders. The script
checks their recorded SHA-256 digests before loading either one.

```sh
tests=integration/tests/d1_single_run
python3 "$tests/verify_d1_machines.py" /path/to/23.5.0/d1_board.py /path/to/fs23/d1_board.py |
  cmp - "$tests/d1_board_machines.json"
```

### Replaying earlier runs

The D1.1 study's fs23 runs and its private candidate packages used an
earlier builder in which plain `MinorCPU` had the C906 timing, a 1008MHz
default clock, the AXI port at CPU / 2 and the Nezha DDR3 channel. This
builder reads the same command line as the generic MinorCPU on the
23.5.0 memory side, at 1GHz when the line has no `--cpu-clock`. To
rebuild the earlier machine:

1. Replace `--cpu-type=MinorCPU` with `--cpu-type=C906MinorCPU`, or add
   it when the line has no `--cpu-type`.
2. Add `--cpu-clock=1008MHz` when the line has no `--cpu-clock`.
3. Add `--axi-divider=2` unless the line has `--no-caches`.
4. Add `--dram-bus-clock=396MHz --dram-ranks=2 --dram-device-width=16
   --dram-tck=1263ps`.

Through HFIM, set `cpu.model: C906MinorCPU` and `cpu.clock: 1008MHz` in
the board file and pass the options in `gem5_args`, as above. With
`HFIM_C906_PROBES` set, `test_d1_board.py` applies these steps to the
command line of each fs23 probe. Every parameter the builder then sets
equals the value in the `config.ini` gem5 wrote for that run, and the
unchanged command line does not. The steps rebuild the machine. The
results of a replay also depend on the simulator binary, the image and
the inputs, so compare them before treating them as identical.

## Run shape

This minimal example uses the generic D1 configuration. To keep the
measured timing, replace its `gem5_args` block with
`include: _timing-single-run.yaml` as described above.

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
board built with `--no-caches` reads memory directly. In both cases Minor
also supplies the observed thread's committed writes still waiting in its
store buffer. SE runs keep the translating proxy they had.

The dump is taken at the first commit of `fim_exit`. That commit closes
the window immediately. A later commit cannot change the captured bytes.
This matters on wider CPU configurations because `exitSimLoopNow` only
queues the exit.

A retired store can still be in the store buffer or waiting for a
write-allocate miss. Neither the cache nor memory may have its new
bytes yet. On the D1 with or without L1 caches, the observer applies
pending committed stores from the observed thread to the copy, oldest
first. Each fragment covers only its enabled bytes. A completed write
leaves the cache's current value authoritative. The observer never
drains the queue, writes back a line or advances the simulation.
The `pending` test checks a final store waiting for a retry at the
exit instruction. Compare a fault-free dump to an independent result
before using it as a golden.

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
| C906MinorCPU, exit status 86 and one `FIM_SIMULATOR_STOP_V1 unmodeled_data_response`, `unmodeled_store_response` or `unmodeled_cache_response` line (an error response the model has no rule for: a prefetch, a store conditional, or an L1 fill that fails with a snoop the cache cannot retire; in 23.7.0 every load and store nothing answers) | infrastructure_failure (hfim 1.19.4) |
| generic MinorCPU, `fatal: Received error response packet` or the cache assertion `!is_error` (an access nothing answers) | infrastructure_failure (hfim 1.19.4), timeout in an earlier core |
| any other gem5 fatal, panic or failed assertion | infrastructure_failure (hfim 1.19.4), crash in an earlier core |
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
match. Since 23.7.0 C906MinorCPU takes this trap for a fetch that nothing
answers too. Before, it ran the bytes of the error reply as instructions,
which are not memory contents, and the same run could end differently
when repeated.

A load or store to an address nothing answers gets an error response
from the bus. The generic MinorCPU does not model it: it ends gem5 with
a fatal, and a store already in the store buffer was dropped.

C906MinorCPU, since 23.8.0, does what the OpenC906 core does
(`executeC906BusError`, off for every other CPU). The core has retired
a load before its data is back, so the fault of a failed read is not
precise:

- The read gives all ones in place of the data, extended as the load
  extends it (`lfb_dc_data` in `aq_lsu_lfb.v`). The line is not kept, so
  the next access to it fails again.
- The trap has cause 5 (load access fault), or 7 for LR and AMO, and
  `mtval` holds the physical address of the access (`aq_lsu_dc.v`,
  `aq_rtu_retire.v`). `mepc` is the instruction after the last one that
  retired, so no instruction is skipped or run twice when the handler
  returns.
- The core runs on behind the failed read. The trap is taken after the
  first later instruction that reads the register the load wrote, that
  writes it and is not a memory access itself (the write-after-write
  stall of `aq_idu_id_ctrl.v`), or that flushes the pipeline when it
  retires (a CSR write, an xRET). Each of them waits in the core for
  the response. (A store that reads it only as its data does not wait
  in the core and does in the model: see Open points.) If no such instruction comes, the trap is taken after
  as many instructions as the response took cycles on the model's bus.
- The address register an incrementing T-Head load writes back is not
  read data (`aq_lsu_ag.v`). An instruction that uses only that register
  does not wait.
- An instruction that traps by itself gives its PC to the bus fault:
  cause and `mtval` are those of the failed read.
- A second failed read gets its own trap, after the first instruction
  of the first handler. The two halves of a T-Head paired load are two
  reads. When the awaited value is that of the second read, both
  responses are back before anything retires and there is one trap with
  the first address.
- An interrupt taken first drops the pending fault.
- A checkpoint holds the faults that are still pending, and the run
  restored from it takes them with the cause, address and saved PC of
  the first run. Another CPU model cannot take them: gem5 ends with a
  fatal when a switch away from C906MinorCPU is asked for while one is
  pending, and when such a checkpoint is restored into a MinorCPU that
  has `executeC906BusError` off. The other CPU models of gem5 (the
  simple ones, O3) do not read these fields: restored there, the
  pending faults are lost without a message.
- A store that gets an error response is dropped and the run goes on.
  The core does not look at the write response (`pad_biu_bresp` is
  unused in `aq_biu_write_channel.v`), and a store whose line could not
  be read goes to the bus (`aq_lsu_stb_entry.v`). Each part of a store
  that crosses a line is its own write. Once a part is dropped the
  store buffer no longer answers a load from that store: the load waits
  until the store has left and goes to the bus itself.

`timing/bus_error.S` checks these rules on the RTL and on the model
([Validation of 23.8.0](#validation-of-2380-21-dec-2026)).

What has no such rule still stops gem5 through an exit event, as in
23.7.0: an error response to a prefetch or to a store that does not go
through the store buffer (a store conditional), and an L1 fill whose
error response meets a deferred snoop the cache cannot retire. gem5
writes one line, `FIM_SIMULATOR_STOP_V1` and the reason, to stderr,
dumps its stats and exits with status 86. hfim 1.19.4 records that row
as `infrastructure_failure`, outside the outcome rates and the sampling
count, because the guest outcome is not known. An earlier core counted
MinorCPU's fatal as a timeout. Report the excluded share next to the
rates: it is not random, since only a fault that sends an access astray
can cause it. SE runs keep their own crash checks.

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

hfim-sim-gem5 23.8.0:

- C906MinorCPU on the D1 board: a load, LR or AMO that gets an error
  response reads all ones and raises the load (cause 5) or store
  (cause 7) access fault late, where the OpenC906 core takes it
  (`executeC906BusError`, off for every other CPU). In 23.7.0 it
  stopped gem5 as `unmodeled_data_response`.
- C906MinorCPU on the D1 board: a store in the store buffer that gets
  an error response is dropped and the run goes on. In 23.7.0 it
  stopped gem5 as `unmodeled_store_response`.
- The two reasons remain for a prefetch and for a store that does not
  go through the store buffer. `unmodeled_cache_response` is unchanged.
- A checkpoint of C906MinorCPU holds the access faults still pending
  (`busFault*` in the thread section). A checkpoint without them
  restores as before. One with them does not restore into a MinorCPU
  without the model: gem5 ends with a fatal. Another CPU model does not
  read them.
- A run without such an access is the same as on 23.7.0, tick for tick.
- The generic MinorCPU, the other platforms and SE are unchanged.

hfim-sim-gem5 23.7.0:

- C906MinorCPU on the D1 board: an instruction fetch that gets an error
  response raises the RISC-V instruction access fault
  (`fetch1RaiseAccessFault`, off for every other CPU).
- C906MinorCPU on the D1 board: a load or a store that gets an error
  response, or an L1 fill whose error response meets a deferred snoop the
  cache cannot retire, stops gem5 with exit status 86 and one
  `FIM_SIMULATOR_STOP_V1` line on stderr, after the stats are written.
  The reasons are `unmodeled_data_response`, `unmodeled_store_response`
  and `unmodeled_cache_response`.
- A golden that checkpoints at `--checkpoint-symbol` keeps such a stop
  when it arrives while gem5 drains for the checkpoint. gem5's own drain
  discards the event and would then never finish.
- The generic MinorCPU, the other platforms and SE are unchanged.

hfim-sim-gem5 23.6.0:

- `d1_board.py`: `--cpu-type=C906MinorCPU` selects the C906 pipeline,
  decoder and L1 timing. `MinorCPU`, its aliases and no `--cpu-type`
  keep gem5's generic MinorCPU. `--cpu-clock` defaults to 1GHz for
  every CPU.
- `d1_board.py`: `--axi-divider` adds the C906's 128-bit AXI port, and
  `--dram-bus-clock`, `--dram-ranks`, `--dram-device-width` and
  `--dram-tck` model a DDR3 channel on the D1's 16-bit interface. Without
  them the memory side is that of 23.5.0. Values are checked before gem5
  builds anything.
- A `C906MinorCPU` run prints whether it is the calibrated Nezha D1
  machine, and otherwise which settings differ.
- At `fim_exit`, MinorCPU supplies committed stores still waiting in its
  store buffer to the observed variables, with or without L1 caches.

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

## Validation of 23.7.0 (20 Dec 2026)

Seeded prefixes of five earlier D1 cache campaigns on the calibrated
Nezha machine (four L1I, one L1D, 1,300 draws) were run again with the
23.7.0 build and the hfim change that reads status 86. Every fault list
prefix and golden matched the 23.6.0 campaigns.

- No run ended gem5 with a fatal, a panic or a failed assertion. The 73
  draws that did so on 23.6.0 ended as 37 timeouts and 36 stops with
  status 86.
- 1,181 of the 1,198 draws that had reached `fim_exit` on 23.6.0 gave the
  same outcome, exit code and injection report. The other 17 now stop as
  `unmodeled_store_response`: on 23.6.0 their store to an address nothing
  answers was dropped and the run went on.
- Rows left out per campaign: 1.0 % on L1D, 3.5 % to 5.7 % on L1I.
- Draws that had written 2.7 to 5.2 GB of bad-address warnings on 23.6.0
  wrote under 2 MB and ended as the same timeout.
- With an identical gem5 configuration, 4 of 12 draws that reached an
  unanswered fetch on 23.6.0 ended differently from their first run. The
  8 draws run twice on 23.7.0 gave the same result both times.

## Validation of 23.8.0 (21 Dec 2026)

The rules of the bus error model were read from the public OpenC906 RTL
and then measured on it. `timing/bus_error.S` ran on the RTL (commit
b0c06eb, iverilog 11) with the error slave of its testbench forced to
answer every read and write with an error (`timing/bus_error.v`), and on
the model.

- OpenC906 ends the program with `TEST PASS`. The model ends it at
  `fim_exit` with `a0` = 0. In the 25 compared cases the log the model
  wrote is the log of OpenC906: cause, saved PC, `mtval` and the
  registers the handler sees, for every trap.
- In the case where nothing reads the value, both take the same trap.
  The loop behind the load ran 44 turns on OpenC906 and 57 on the
  model: the two buses take a different time to answer.
- 23.7.0 stops the same program at its first failed load with status 86.
- A two-stage golden that takes its checkpoint with two faults pending
  (at `both_pending`), and one that takes it with one pending (at
  `spin`), end at `fim_exit` with `a0` = 0. Their logs after the restore
  are those of the run without a checkpoint in every trap. One number
  differs, the loop turns before the last trap in the first of the two:
  61 against 57. A restore changes the bus timing of what follows
  (gem5's caches restore empty), and that count is the response time of
  a read that comes later. With the checkpoint inside the loop, where
  the response time is already known, it is 57 and 57.
- The checkpoint with two faults pending, restored with
  `executeC906BusError` off, ends gem5 with the fatal above.
- The 19 other directed programs give the same `a0`, instruction count,
  tick and result as on 23.7.0.

The five seeded prefixes of the 23.7.0 validation (1,300 draws) were run
again through the campaign server with hfim 1.19.4. Every fault list
prefix and golden matched.

- All 1,245 draws that 23.7.0 ran to an end gave the same outcome, exit
  code and injection report.
- None of the 1,300 draws stopped with status 86, and no run ended gem5
  with a fatal, a panic or a failed assertion. No row is left out.
- The 31 draws that had stopped at a failed load: 28 timeouts (the trap
  goes to address 0, as above) and 3 latent_clean.
- The 24 draws that had stopped at a failed store: 9 detected, 9
  latent_clean, 3 sdc and 3 timeouts.

| Prefix | Draws | Same as 23.7.0 | Failed load | Failed store |
|--------|-------|----------------|-------------|--------------|
| ASPIS mmult 64 EDDI+RASM, L1I | 300 | 283 of 283 | 11 timeout, 3 latent_clean | 2 detected, 1 sdc |
| COAST mmult 64 DWR+CFCSS, L1I | 200 | 193 of 193 | 3 timeout | 3 latent_clean, 1 sdc |
| COAST quicksort 4096 DWR+CFCSS, L1D | 200 | 198 of 198 | 1 timeout | 1 detected |
| COAST quicksort 4096 DWR+CFCSS, L1I | 300 | 286 of 286 | 6 timeout | 6 detected, 1 sdc, 1 timeout |
| HLH mmult 64 TMR, L1I | 300 | 285 of 285 | 7 timeout | 6 latent_clean, 2 timeout |

The 3 latent_clean rows after a failed load are three faults in one
line of code that runs just before `fim_exit`. One was run again with
the execute trace on, on the first build below: the load failed 25
instructions and 136 cycles before `fim_exit`, its response had taken
235 cycles, and no instruction read the value. The run reached
`fim_exit` with the fault still pending. The other two fail later in
the same code.

The replays ran twice. The first build had the model without the write
stall, the address register rule, the checkpoint of pending faults and
the rule for a store that lost a part; it also counted the cycles up to
the commit of the load. The second build has the model as described
here. All 1,300 rows of the second run equal those of the first, and
the numbers above hold for both.

## Open points

- The late trap of a failed read follows the public OpenC906 RTL, with
  the error response forced in its testbench. Whether the bus of the D1
  answers an address nothing owns with an error, and after how many
  cycles, has no board measurement. The model's own bus timing sets how
  far a run gets when nothing waits for the value.
- Seven parts of the core's behaviour are simplified. The model waits at
  every instruction gem5 serializes after; the core does not flush for a
  CSR read or a T-Head SYNC and runs on behind them
  (`iui_inst_flush` in `aq_cp0_iui.v`). A return the core mispredicts
  also waits for the response; the model has another predictor and lets
  the cycle count decide. A second failed read traps after the first
  instruction of the first handler, as on the RTL platform when the two
  reads are adjacent; reads further apart trap later in the handler
  there. A load that crosses a line reads all ones in every byte when
  either part fails. A third load into a register that two failed reads
  have still to write stalls in the core (`aq_idu_id_ctrl.v`); the
  model lets it retire. A store that only writes out the pending value
  does not wait in the core: after `ld s1,0(s2); sd s1,8(s0);
  addi s5,s5,1; addi s3,s1,1` with the first read failed, OpenC906 traps
  behind the last instruction, and so it does with `th.sdia` in place
  of `sd`. The model takes every source register as a reason to wait
  and traps behind the store, two instructions earlier. A store whose
  address is the pending value waits on both. The core retires the two
  halves of a T-Head paired load one by one and can trap between them:
  after a failed `lbu s1,0(s2)`, `th.ldd s3,s8,(s1),0,4` writes `s3`,
  leaves `s8` and is itself the saved PC. The model takes a trap only
  at the end of an instruction, so behind the whole pair, with both
  registers written. Both were measured on the RTL after the validation
  above and are not in `bus_error.S`. The model ran the two store
  sequences and traps as said. It ran the pair sequence too, but shows
  nothing about it: the address the pair reads (the all ones of the
  failed read) is no memory on the D1, so the two reads of the pair
  fail as well. A pair that reads memory behind a pending base
  register could not be built for the D1 map.
- Where the trap lands decides nothing in an image without a trap
  handler, as long as the run does not end in between: it goes to
  address 0 from either place and ends as a timeout, as 28 of the 31
  replayed draws above did. The result class differs from the core's
  when `fim_exit` lies between the two places: the core gets there and
  the run has the class of its result, the model has trapped and
  reports a timeout. For the pair the two places are one half of an
  instruction apart. For the store they can be as far apart as the
  response takes: behind the store the core runs on until an
  instruction waits or the response is back, which took 235 cycles in
  the draw traced above. The sequence measured here has two
  instructions in between because the third instruction after the
  failed load reads the value.
- The core has 40 physical address bits. gem5 does not cut an address
  above them, so `mtval` can hold a wider value than on the board.
- An error response to a prefetch or to a store conditional still stops
  the run with status 86.
- A bus fault still pending when the run reaches `fim_exit` is not
  taken: the run is judged there, with the result it has. On the board
  the trap would follow, after the result was written.
- A page-table walk that reads an address nothing answers is not covered
  by the stop. The walker does not take the error response and gem5 ends
  on a TLB assertion, as in 23.6.0. It needs a guest that has turned
  Sv39 on, which the single-run images never do. hfim 1.19.4 records that
  end as `infrastructure_failure` too, by the process status.

- With `--checkpoint-symbol` at the window start (`fim_init`), the
  golden's `fim_init_icount` is 0 and the core draws the instant through
  its fallback, `[0, total_instructions]`: the same window, but its log
  line says the markers are absent. The boot-from-reset shape above does
  not take this path.
- The hang budget (`hang_icount_factor` x the golden's
  `total_instructions`) counts committed instructions from the start of the
  run, from reset here. A timeout on gem5 and on QEMU are the same class,
  not the same instant: QEMU cuts by its icount, gem5 by commits.
- The C906MinorCPU profile is single-issue and in order. Its direction
  predictor, prefetch traffic, completion of cold loads and external
  memory timing remain approximations. A cold load can retire on the
  C906 with a fill outstanding. Minor waits for the response to retire it.
- The board timing was compared only on the calibrated Nezha machine.
  Another clock, AXI divider or DDR3 setting runs the same core model,
  but its whole-program timing has no board measurement.
- MinorCPU timing and the L1 geometry decide which lines are resident and
  dirty at an instant; QEMU has no cache, so the cache campaigns have no
  QEMU counterpart to agree with. What must agree is the no-fault golden:
  its `result` equals `expected-result.json`.
