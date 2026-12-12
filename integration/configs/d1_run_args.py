# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

# Options shared by fim_golden_d1.py and fim_inject_d1.py: the ones
# hfim passes to every gem5 golden/injection script, and the D1 run
# controls a campaign adds through gem5_args.

import argparse

from d1_board import add_board_args, fail


def run_parser(description):
    parser = argparse.ArgumentParser(description=description)
    add_board_args(parser)
    # hfim's arguments
    parser.add_argument("--cmd", required=True, help="the image (ELF)")
    parser.add_argument("--checkpoint-dir", default="")
    parser.add_argument(
        "--checkpoint-at-end", action="store_true",
        help="taken for hfim; the D1 golden checkpoints at "
        "--checkpoint-symbol instead",
    )
    parser.add_argument("--max-insts", type=int, default=0)
    parser.add_argument("--max-ticks", type=int, default=0)
    parser.add_argument("--state-dump", default="")
    parser.add_argument("--observable-vars", default="")
    parser.add_argument("--fim-init-addr", type=lambda s: int(s, 0), default=0)
    parser.add_argument("--fim-exit-addr", type=lambda s: int(s, 0), default=0)
    parser.add_argument("--board", default=None, help="ignored (SE board spec)")
    parser.add_argument("--mem-type", default=None, help="ignored")
    # D1 run controls (a campaign's gem5_args)
    parser.add_argument(
        "--checkpoint-symbol", default="",
        help="the golden checkpoints at the first commit of this symbol; "
        "every run (golden and injections) then starts there",
    )
    parser.add_argument(
        "--window-start", default="",
        help="symbol whose first commit after the checkpoint opens the "
        "injection window (when the ELF has no fim_init)",
    )
    parser.add_argument(
        "--window-end", default="",
        help="symbol whose first commit closes the window (no fim_exit)",
    )
    parser.add_argument(
        "--poke", action="append", default=[],
        help="VAR=VALUE@PC[:SIZE]: every commit of PC writes VALUE to VAR "
        "(symbols or numbers); e.g. run_counter=10000@start_timer ends "
        "the image's block, so it reports, after every run",
    )
    parser.add_argument(
        "--stop-after-lines", type=int, default=0,
        help="stop after this many UART lines (counted from the checkpoint)",
    )
    parser.add_argument(
        "--uart-drop-column", type=int, action="append", default=[],
        help="0-based tab-separated column left out of the compared output",
    )
    parser.add_argument(
        "--stop-at-fim-exit", action="store_true",
        help="single-run images (main: init; fim_init; test; fim_exit): "
        "the golden and every injection stop at the first commit of "
        "fim_exit (--fim-exit-addr, else the fim_exit symbol), where the "
        "observable variables are read through the L1D and a0 is the "
        "image's exit code; a run that commits nothing for 1 ms of "
        "simulated time is a hang",
    )
    parser.add_argument("--stage", type=int, default=0, help=argparse.SUPPRESS)
    return parser


def refuse_line_stop_in_single_run(args, script):
    """A single-run image ends at fim_exit; a UART line count could end it
    earlier, on a line the image logs, and the run would be judged without
    its result. The two stops are refused together."""
    if args.stop_at_fim_exit and args.stop_after_lines:
        fail("%s: --stop-after-lines cannot be combined with "
             "--stop-at-fim-exit (a single-run image stops at fim_exit)"
             % script)


def checkpoint_present(path):
    import os

    return bool(path) and os.path.isfile(os.path.join(path, "m5.cpt"))


def parse_observable_vars(spec):
    """--observable-vars "name:addr:size,..." (hfim-core's form) ->
    (addrs, sizes, names). The addresses are physical: the D1 images run
    bare metal without translation."""
    addrs, sizes, names = [], [], []
    for item in (spec or "").split(","):
        item = item.strip()
        if not item:
            continue
        try:
            name, addr, size = item.rsplit(":", 2)
            addrs.append(int(addr, 16) if not addr.startswith("0x")
                         else int(addr, 0))
            sizes.append(int(size, 0))
            names.append(name)
        except ValueError:
            fail("d1: --observable-vars entry %r is not "
                             "name:addr:size" % item)
    return addrs, sizes, names


def arm_single_run(fim, system, args, symbols):
    """Make fim end a --stop-at-fim-exit run at the first commit of
    fim_exit and read the observable variables there, as a load at that
    instruction would see them: the L1D's valid bytes over memory
    (FIMController observe_cache). A board built with --no-caches has no
    L1D; memory then holds every byte, and observe_cache keeps its
    default, no cache."""
    from d1_board import cache_of

    fim.fim_exit_addr = fim.exit_at_pc = exit_pc(args, symbols)
    fim.window_open_at_start = opens_at_checkpoint(args, symbols)
    addrs, sizes, names = parse_observable_vars(args.observable_vars)
    fim.observable_addrs = addrs
    fim.observable_sizes = sizes
    fim.observable_names = names
    l1d = cache_of(system, "l1d")
    if l1d is not None:
        fim.observe_cache = l1d


def exit_pc(args, symbols):
    """The PC whose first commit ends a --stop-at-fim-exit run."""
    from d1_board import symbol_addr

    if args.fim_exit_addr:
        return args.fim_exit_addr
    return symbol_addr(symbols, "fim_exit", "fim_exit")


def window_start_addr(args, symbols):
    from d1_board import symbol_addr

    if args.fim_init_addr:
        return args.fim_init_addr
    if args.window_start:
        return symbol_addr(symbols, args.window_start, "window start")
    return 0


def opens_at_checkpoint(args, symbols):
    """True when the checkpoint is taken at the window's first
    instruction (--checkpoint-symbol fim_init): fim_init commits before
    the checkpoint, so a run restored from it starts inside the window."""
    from d1_board import symbol_addr

    if not args.checkpoint_symbol:
        return False
    start = window_start_addr(args, symbols)
    return bool(start) and start == symbol_addr(
        symbols, args.checkpoint_symbol, "checkpoint")
