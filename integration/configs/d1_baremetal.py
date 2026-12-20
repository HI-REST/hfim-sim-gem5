# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

# A manual run of a bare-metal image on the D1 board (d1_board.py), as the
# board loads it, unchanged.
#
#   gem5.opt d1_baremetal.py --elf IMAGE.elf [--cpu-type minor]
#            [--no-caches] [--lines N] [--max-seconds S]
#            [--fim-report R --fim-at-inst N --fim-cache-addr A ...]
#
# The calibrated Nezha machine (d1_board.py, docs/d1-single-run.md):
#
#   --cpu-type C906MinorCPU --cpu-clock 1008MHz --axi-divider 2
#   --dram-bus-clock 396MHz --dram-ranks 2 --dram-device-width 16
#   --dram-tck 1263ps
#
# The run stops after --lines UART lines (a line is one '\n') or after
# --max-seconds of simulated time. UART output is in <outdir>/uart.txt and,
# as gem5 writes it, in <outdir>/system.platform.terminal.
#
# Fault injection (FIMController): one cache fault at a committed
# instruction count. --fim-probe-pc records the count at which a PC first
# commits (fim_init_icount in <report>.state), to find that count.

import argparse
import os
import sys

import m5
from m5.objects import *

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from d1_board import (add_board_args, build_d1_system, cache_of,
                      finalize_run, is_unmodeled_memory_stop, run)

parser = add_board_args(argparse.ArgumentParser())
parser.add_argument("--elf", required=True, help="bare-metal image (ELF)")
parser.add_argument("--lines", type=int, default=0, help="stop after N lines")
parser.add_argument("--max-seconds", type=float, default=0.0)
parser.add_argument(
    "--chunk-ms", type=float, default=50.0, help="UART check interval"
)
parser.add_argument("--fim-report", default="", help="FIMController report")
parser.add_argument("--fim-cache", choices=["l1d", "l1i"], default="l1d")
parser.add_argument("--fim-cache-addr", type=lambda x: int(x, 0), default=0)
parser.add_argument("--fim-byte", type=int, default=-1)
parser.add_argument("--fim-mask", type=lambda x: int(x, 0), default=1)
parser.add_argument("--fim-at-inst", type=int, default=0)
parser.add_argument("--fim-probe-pc", type=lambda x: int(x, 0), default=0)
args = parser.parse_args()

system = build_d1_system(args, args.elf)

if args.fim_report:
    inject = args.fim_at_inst > 0
    system.fault_injector = FIMController(
        cpu=system.cpu,
        manager=system.cpu,
        enabled=inject,
        fault_type="cache",
        fault_model="bit_flip",
        fault_mask=args.fim_mask,
        inject_at_instruction=args.fim_at_inst,
        fim_init_addr=args.fim_probe_pc,
        output_file=args.fim_report,
        state_dump_file=args.fim_report + ".state",
        dump_registers=False,
        target_cache=cache_of(system, args.fim_cache),
        cache_addr=args.fim_cache_addr,
        cache_byte=args.fim_byte,
    )

root = Root(full_system=True, system=system)
m5.disableAllListeners()
m5.instantiate()

cause, text = run(
    stop_after_lines=args.lines,
    max_ticks=int(args.max_seconds * 1e12) if args.max_seconds else 0,
    chunk_ticks=int(args.chunk_ms * 1e9),
)
open(os.path.join(m5.options.outdir, "uart.txt"), "wb").write(text)
print(
    "d1_baremetal: stop=%s tick=%d lines=%d"
    % (cause, m5.curTick(), text.count(b"\n"))
)
if is_unmodeled_memory_stop(cause):
    finalize_run(cause)
