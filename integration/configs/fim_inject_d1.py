# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Injection run of a D1 bare-metal image (hfim gem5_platform: d1).

Restores the golden's checkpoint (fim_golden_d1.py), injects one fault at
the given committed-instruction count (counted from the checkpoint, as the
golden's window is), applies the same --poke writes, stops after the same
number of UART lines, and writes the compared output to <outdir>/simout.
Cache faults (l1d, l1i) and register faults are supported.

Single-run images (--stop-at-fim-exit): the run stops at the first commit
of fim_exit and the state dump carries the --observable-vars bytes, read
through the L1D (a flipped bit in a dirty line the program wrote is
seen, as a load would see it), a0 there (the exit code: 1 is the
benchmark's own detection) and, for an in-place cache flip, whether the
flipped bit is still in the array at that point and whether its line is
dirty. A run that reaches --max-insts, or commits nothing for 1 ms of
simulated time, ends as a hang (FIM_EXIT_CAUSE: max_insts).
"""

import os
import sys

import m5
from m5.objects import *

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from d1_board import (build_d1_system, cache_of, drop_columns, elf_symbols,
                      fail, parse_pokes, run, single_run_cause,
                      symbol_addr)
from d1_run_args import (checkpoint_present, exit_pc, opens_at_checkpoint,
                         parse_observable_vars, refuse_line_stop_in_single_run,
                         run_parser)


def main():
    parser = run_parser("FIM injection run on the D1 board")
    parser.add_argument("--checkpoint-restore", type=int, default=1)
    parser.add_argument("--fault-type", required=True)
    parser.add_argument("--fault-target", required=True)
    parser.add_argument("--fault-model", default="bit_flip")
    parser.add_argument("--fault-mask", type=lambda s: int(s, 0), default=0)
    parser.add_argument("--inject-at-instr", type=int, default=0)
    parser.add_argument("--warmup-instr", type=int, default=0)
    parser.add_argument("--fault-persistence", default="transient")
    parser.add_argument("--injection-report", default="")
    parser.add_argument("--cache-set", type=int, default=-1)
    parser.add_argument("--cache-way", type=int, default=-1)
    parser.add_argument("--cache-byte", type=int, default=-1)
    parser.add_argument("--cache-valid-pick", type=int, default=-1)
    parser.add_argument("--cache-ecc", action="store_true")
    parser.add_argument("--cache-ecc-scope", default="data")
    parser.add_argument("--check-bit-fault", action="store_true")
    for level in ("l1d", "l1i", "l2"):
        parser.add_argument("--cache-ecc-policy-" + level, default="")
    parser.add_argument("--dump-cache-dirty", action="store_true")
    args = parser.parse_args()

    refuse_line_stop_in_single_run(args, "fim_inject_d1")
    if args.observable_vars and not args.stop_at_fim_exit:
        fail("fim_inject_d1: observable_outputs need "
                         "--stop-at-fim-exit on the D1 board (the variables "
                         "are read at fim_exit); without it the UART output "
                         "is compared")
    if args.fault_type not in ("cache", "register"):
        fail("fim_inject_d1: fault type %r is not supported on "
                         "the D1 board (cache, register)" % args.fault_type)
    # With --checkpoint-symbol the golden's window counts from its
    # checkpoint: an injection without it would count from reset and land
    # in the boot, so it refuses instead.
    if (args.checkpoint_symbol or args.checkpoint_dir) and \
            args.checkpoint_restore and \
            not checkpoint_present(args.checkpoint_dir):
        fail("fim_inject_d1: no checkpoint in %r; the golden "
                         "writes it (--checkpoint-symbol)" % args.checkpoint_dir)
    symbols = elf_symbols(args.cmd)

    system = build_d1_system(args, args.cmd)
    pcs, addrs, values, sizes = parse_pokes(args.poke, symbols)
    fim = FIMController(
        cpu=system.cpu,
        manager=system.cpu,
        enabled=True,
        fault_type=args.fault_type,
        target_name=args.fault_target,
        fault_mask=args.fault_mask,
        fault_model=args.fault_model,
        inject_at_instruction=args.inject_at_instr,
        warmup_instructions=args.warmup_instr,
        fault_persistence=args.fault_persistence,
        cache_set=args.cache_set,
        cache_way=args.cache_way,
        cache_byte=args.cache_byte,
        cache_valid_pick=args.cache_valid_pick,
        cache_ecc_enabled=args.cache_ecc,
        cache_ecc_scope=args.cache_ecc_scope,
        check_bit_fault=args.check_bit_fault,
        output_file=args.injection_report,
        state_dump_file=args.state_dump,
        dump_registers=bool(args.state_dump),
        dump_cache_dirty=args.dump_cache_dirty,
        fim_init_addr=args.fim_init_addr or (
            symbol_addr(symbols, args.window_start, "window start")
            if args.window_start else 0),
        fim_exit_addr=args.fim_exit_addr or (
            symbol_addr(symbols, args.window_end, "window end")
            if args.window_end else 0),
        poke_pcs=pcs,
        poke_addrs=addrs,
        poke_values=values,
        poke_sizes=sizes,
    )
    if args.fault_type == "cache":
        level = args.fault_target.lower()
        cache = cache_of(system, level)
        if cache is None:
            fail("fim_inject_d1: no %r cache on the D1 board "
                             "(l1d, l1i)" % args.fault_target)
        fim.target_cache = cache
        fim.cache_ecc_policy = getattr(args, "cache_ecc_policy_" + level, "")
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
    if args.checkpoint_dir and args.checkpoint_restore:
        m5.instantiate(args.checkpoint_dir)
    else:
        m5.instantiate()
    print("FIM Injection Run: %s" % args.cmd)
    print("Fault: %s target=%s model=%s mask=0x%x at_instr=%d"
          % (args.fault_type, args.fault_target, args.fault_model,
             args.fault_mask, args.inject_at_instr))

    cause, text = run(stop_after_lines=args.stop_after_lines,
                      max_ticks=args.max_ticks,
                      progress=(system.cpu.totalInsts
                                if args.stop_at_fim_exit else None))
    if args.stop_at_fim_exit:
        cause = single_run_cause(cause)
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
