# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

# Options shared by fim_golden_d1.py and fim_inject_d1.py: the ones
# hfim-core passes to every gem5 golden/injection script, and the D1 run
# controls a campaign adds through gem5_args.

import argparse

from d1_board import add_board_args


def run_parser(description):
    parser = argparse.ArgumentParser(description=description)
    add_board_args(parser)
    # hfim-core's arguments
    parser.add_argument("--cmd", required=True, help="the image (ELF)")
    parser.add_argument("--checkpoint-dir", default="")
    parser.add_argument(
        "--checkpoint-at-end", action="store_true",
        help="taken for hfim-core; the D1 golden checkpoints at "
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
    parser.add_argument("--stage", type=int, default=0, help=argparse.SUPPRESS)
    return parser


def checkpoint_present(path):
    import os

    return bool(path) and os.path.isfile(os.path.join(path, "m5.cpt"))
