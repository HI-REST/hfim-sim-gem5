# Paired OpenC906 and D1 MinorCPU timing checks

These programs have a common payload at offset `0x100`. The two
startup sequences account for different boot addresses and the RTL
cache control registers. A hardware pass writes the smart_run pass
signature. The D1 golden stops at `fim_exit` and checks the exit code
and the 64-bit object named `result`.

| Program | Invariant |
|---|---|
| `scalar` | On hits, measure the gaps after integer producers, dependent and independent loads, a multiply, and branches. Separate redirects by alignment and load dependence. |
| `fills` | Verify all 192 demand addresses, including the absence of an extra read after the last branch. Five independent cold misses overlap before the first data returns. |
| `pages` | Read five lines from different pages, then five from the same page. Repeat three times to distinguish the cold page lookup from forwarding on a hit. |
| `fence` | Follow a pair of loads and a store with barriers and integer instructions. Every instruction must occupy its own retirement edge. |
| `pending` | A committed final store still waiting for a retry must be visible to the observer at the next instruction. An older halfword store overlaps its range. |
| `dependencies` | A load followed by a multiply and add has one and two empty retirement edges respectively. Check all eleven warm repetitions. |
| `reservations` | A load and a multiply write the same register. Neither may erase the other's dependency. The hardwired zero register works in either multiply input. |
| `writers` | Check repeated writes from the same unit, writes from different units, and writes to zero on all fifteen warm repetitions. |
| `redirect_trap` | The breakpoint between two loads must transfer to the handler. Check the cause, saved PC, destination register and every demand read. |
| `illegal_trap` | A decoded illegal instruction between two loads must discard the second read and report the correct guest exception. |
| `fp_disabled` | With `mstatus.FS` off, `fadd.s` must enter the handler at its own PC. Only the first load reaches the data cache. |
| `fp_disabled_move` | Repeat with `fmv.x.w`, which reads a floating-point register and writes an integer register. |
| `fp_enabled_move` | With floating point enabled, the same move completes and both data lines are read. |
| `overlap_fence` | Two fences surround an independent load. Each access must wait for the earlier fence to finish. |
| `load_pair` | Two halves of a paired load reach the two destinations, with one architectural instruction counted. |
| `alias_pair` | Changing a single bit of the paired load makes both halves write the same register. The second value survives and execution continues. |
| `pair_base` | Check the effective addresses when either or both destinations coincide with the address register. |
| `pair_lanes` | Exercise both store widths, all three load forms, sign and zero extension, both zero destinations and a cache line crossing. |
| `pair_repeat` | Compare warm reads into distinct and repeated destinations across eleven repeats. |
| `bus_error` | A read the bus answers with an error gives all ones and traps late. Twenty-five cases log cause, saved PC, address and registers; the log of both machines must be the table in the program. A store that fails is dropped. |

The [XTheadMemPair specification](https://github.com/XUANTIE-RV/thead-extension-spec/blob/master/xtheadmempair/ldd.adoc)
reserves overlapping destinations. The D1 profile follows the measured
[OpenC906 split logic](https://github.com/XUANTIE-RV/openc906/blob/b0c06eb1f8b3bae663bd8b87eac89ff48e68a57f/C906_RTL_FACTORY/gen_rtl/idu/rtl/aq_idu_id_split.v#L150-L257).
Its two scalar operations have the same instruction address. The checker
compares both operations, the demand addresses and the architectural
instruction count. The hardware reference here is public RTL. These
reserved forms have no portable result and have no physical D1 measurement.

## Building the reference

Use the [OpenC906 RTL at b0c06eb](https://github.com/XUANTIE-RV/openc906/tree/b0c06eb1f8b3bae663bd8b87eac89ff48e68a57f)
with the unmodified smart_run platform, Icarus Verilog and an RV64
bare-metal GCC toolchain. From the simulator repository root, set
`OPEN` to the absolute path of this checkout. Repeat with a fresh
output directory for each program.

```sh
set -eu
case_name=scalar
suite="$PWD/integration/tests/d1_single_run"
out=$(mktemp -d)
pair="$out/$case_name"
python3 "$suite/timing/build_pair.py" "$case_name" "$pair"
export CODE_BASE_PATH="$OPEN/C906_RTL_FACTORY"
(
    cd "$OPEN/smart_run/work"
    iverilog -o "$pair/probe.vvp" -g2012 -Diverilog=1 -DIVERILOG_SIM -DNO_DUMP \
      -f "$CODE_BASE_PATH/gen_rtl/filelists/C906_asic_rtl.fl" \
      -f "$CODE_BASE_PATH/gen_rtl/filelists/tdt_dmi_top_rtl.fl" \
      -c ../logical/filelists/smart.fl -c ../logical/filelists/tb.fl \
      "$suite/timing/observe.v"
    cd "$pair"
    vvp probe.vvp >wave.log
    grep -q 'TEST PASS' run_case.report
)
```

`bus_error` needs a bus that answers with an error, which the error
slave of smart_run does not do. Add `"$suite/timing/bus_error.v"` to the
`iverilog` command for this program: it forces `SLVERR` on the read and
write responses of that slave and prints the trap log. The table at
`expect` in `bus_error.S` is that log; after a change to the program,
take the table from the `LOG` lines of the new RTL run.

## Checking a server golden

Use the server HFIM client to prepare the D1 golden for `$pair/gem.elf`
on the calibrated Nezha machine: `C906MinorCPU` at 1008 MHz with the
default D1 L1 geometry, and `gem5_args` holding `--stop-at-fim-exit`,
`--axi-divider=2`, `--dram-bus-clock=396MHz`, `--dram-ranks=2`,
`--dram-device-width=16` and `--dram-tck=1263ps`. Plain `MinorCPU` is
gem5's generic MinorCPU and fails these checks. Select exact comparison
of `result` as `int64_t[1]`; for `bus_error` also observe `table` as
`int64_t[512]`, the log its check compares. Start at reset. Use a separate diagnostic image with trace output
`pipeline.log.gz`. Before the simulation loop, enable `ExecEnable`,
`ExecOpClass`, `ExecUser`, `ExecKernel`, `ExecMicro`, `ExecMacro`,
`Branch`, `MinorExecute`, `MinorMem`, `MinorScoreboard`, `Fetch`, `Decode`
and `Cache`. Retain the HFIM state dump. The redirect check requires
the `Branch` flag even with instruction tracing enabled.
Set `M5OUT` to this golden's output directory.

```sh
python3 "$suite/verify_c906_probe.py" "$case_name" "$M5OUT" "$pair"
# bus_error has its own check and needs no trace output:
python3 "$suite/verify_c906_bus_error.py" "$M5OUT" "$pair"
c++ -std=c++17 -Wall -Wextra -Werror -pedantic -Igem5/src \
    "$suite/test_c906_btb.cc" -o "$out/check-btb"
"$out/check-btb"
c++ -std=c++17 -Wall -Wextra -Werror -pedantic -Igem5/src \
    "$suite/test_c906_bare_dtlb.cc" -o "$out/check-dtlb"
"$out/check-dtlb"
```

A gap counts idle retirement edges between consecutive instructions,
excluding the instructions themselves. A correctly predicted branch
and a redirected branch use separate groups. The two predictors may
redirect on different iterations. Compare architectural PC order and
the penalty when a redirect occurs. The smart_run backing memory is
different from D1 DDR. Use the actual board executables for the
end-to-end timing comparison.

## Run the regression suite

For each program name in the table, put the RTL result directory
under `$HFIM_C906_PROBES/<name>/rtl` and the server's diagnostic golden
under `$HFIM_C906_PROBES/<name>/m5out`. Links to read-only directories
work. Export the variable and run the suite from the repository root.

```sh
export HFIM_C906_PROBES
test -d "$HFIM_C906_PROBES"
python3 -m pytest -q integration/tests/d1_single_run
```

With the variable set, a missing program or incomplete trace fails the
suite. Without it, only the C++, argument and builder tests run and the
paired tests are reported as skipped. A timing validation requires every
pair. The probes recorded before `C906MinorCPU` existed name
`--cpu-type=MinorCPU` on their command line. `test_d1_board.py` replays
them with the steps in `docs/d1-single-run.md` (Replaying earlier runs)
and compares the result with their `config.ini`.
