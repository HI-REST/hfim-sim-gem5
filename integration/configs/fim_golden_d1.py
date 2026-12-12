# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Golden run of a D1 bare-metal image (hfim gem5_platform: d1).

With --checkpoint-dir and --checkpoint-symbol the golden runs in two
stages in one container: stage 1 boots the image and checkpoints at the
first commit of the symbol; stage 2 (this script again, exec'd) restores
that checkpoint and runs the reference the injections are compared with.
Injections restore the same checkpoint, so the golden and every injection
count instructions from the same point and start from the same state.

Stage 2 records the window (fim_init/fim_exit, or --window-start/
--window-end) in the state dump, applies the --poke writes, stops after
--stop-after-lines UART lines, and writes the UART text, minus the
--uart-drop-column columns, to <outdir>/simout: the output hfim
compares.

Single-run images (--stop-at-fim-exit, with --checkpoint-symbol fim_init):
stage 2 stops at the first commit of fim_exit and the state dump carries
the --observable-vars bytes, read through the L1D as a load would read
them, and a0 there (the image's exit code). That dump is the reference
hfim-core compares every injection's dump with. The golden must reach
fim_exit, or it fails.
"""

import os
import sys

import m5
from m5.objects import *

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from d1_board import (build_d1_system, cache_of, drop_columns, elf_symbols,
                      parse_pokes, run, symbol_addr)
from d1_run_args import (checkpoint_present, exit_pc, opens_at_checkpoint,
                         parse_observable_vars, refuse_line_stop_in_single_run,
                         run_parser)
from d1_board import CAUSE_FIM_EXIT, fail


def main():
    args = run_parser("FIM golden run on the D1 board").parse_args()
    refuse_line_stop_in_single_run(args, "fim_golden_d1")
    if args.observable_vars and not args.stop_at_fim_exit:
        fail("fim_golden_d1: observable_outputs need "
                         "--stop-at-fim-exit on the D1 board (the variables "
                         "are read at fim_exit); without it the UART output "
                         "is compared")
    symbols = elf_symbols(args.cmd)
    stage1 = (args.stage == 0 and args.checkpoint_dir
              and args.checkpoint_symbol)

    system = build_d1_system(args, args.cmd)
    fim = FIMController(cpu=system.cpu, manager=system.cpu, enabled=False,
                        dump_registers=False)
    if stage1:
        fim.exit_at_pc = symbol_addr(symbols, args.checkpoint_symbol,
                                     "checkpoint")
    else:
        fim.fim_init_addr = args.fim_init_addr or (
            symbol_addr(symbols, args.window_start, "window start")
            if args.window_start else 0)
        fim.fim_exit_addr = args.fim_exit_addr or (
            symbol_addr(symbols, args.window_end, "window end")
            if args.window_end else 0)
        pcs, addrs, values, sizes = parse_pokes(args.poke, symbols)
        fim.poke_pcs, fim.poke_addrs = pcs, addrs
        fim.poke_values, fim.poke_sizes = values, sizes
        fim.state_dump_file = args.state_dump
        if args.stop_at_fim_exit:
            fim.fim_exit_addr = fim.exit_at_pc = exit_pc(args, symbols)
            fim.window_open_at_start = opens_at_checkpoint(args, symbols)
            obs_addrs, obs_sizes, obs_names = parse_observable_vars(
                args.observable_vars)
            fim.observable_addrs = obs_addrs
            fim.observable_sizes = obs_sizes
            fim.observable_names = obs_names
            fim.observe_cache = cache_of(system, "l1d")
    system.fault_injector = fim
    if args.max_insts:
        system.cpu.max_insts_any_thread = args.max_insts

    root = Root(full_system=True, system=system)
    m5.disableAllListeners()
    if args.stage == 2:
        m5.instantiate(args.checkpoint_dir)
    else:
        m5.instantiate()

    if stage1:
        cause, _ = run(max_ticks=args.max_ticks)
        if cause != CAUSE_FIM_EXIT:
            fail("fim_golden_d1: the image never reached %s (%s)"
                             % (args.checkpoint_symbol, cause))
        m5.checkpoint(args.checkpoint_dir)
        print("fim_golden_d1: checkpoint at %s, tick %d -> %s"
              % (args.checkpoint_symbol, m5.curTick(), args.checkpoint_dir))
        if not checkpoint_present(args.checkpoint_dir):
            fail("fim_golden_d1: no checkpoint written")
        sys.stdout.flush()
        sys.stderr.flush()
        exe = os.readlink("/proc/self/exe")
        os.execv(exe, [exe, "--outdir=" + m5.options.outdir,
                       os.path.abspath(sys.argv[0])]
                 + sys.argv[1:] + ["--stage", "2"])

    cause, text = run(stop_after_lines=args.stop_after_lines,
                      max_ticks=args.max_ticks,
                      progress=(system.cpu.totalInsts
                                if args.stop_at_fim_exit else None))
    if args.stop_at_fim_exit and cause != CAUSE_FIM_EXIT:
        fail("fim_golden_d1: the golden never reached fim_exit "
                         "(%s at tick %d)" % (cause, m5.curTick()))
    out = m5.options.outdir
    open(os.path.join(out, "uart.txt"), "wb").write(text)
    open(os.path.join(out, "simout"), "wb").write(
        drop_columns(text, set(args.uart_drop_column)))
    print("Exiting @ tick %d because %s" % (m5.curTick(), cause))
    print("FIM_EXIT_CAUSE: %s" % cause)
    print("FIM_TOTAL_INSTRUCTIONS: %d" % system.cpu.totalInsts())
    m5.stats.dump()
    import _m5.core
    _m5.core.doExitCleanup()


if __name__ == "__m5_main__":
    main()
