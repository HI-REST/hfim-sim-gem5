# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""
gem5 checkpoint restore test script for FIM.

Restores a checkpoint and continues execution without fault injection.
Used for verifying checkpoint create/restore roundtrip.

Usage:
    gem5.opt --outdir=m5out fim_restore.py \
        --cmd=quicksort_dmr \
        --checkpoint-dir=golden/checkpoints \
        --checkpoint-restore=1
"""

import argparse
import os
import sys

import m5
from m5.objects import *

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fim_system import add_common_args, build_system


def parse_args():
    parser = argparse.ArgumentParser(description="FIM checkpoint restore test")
    add_common_args(parser)
    parser.add_argument("--checkpoint-dir", type=str, required=True,
                        help="Path to checkpoint directory")
    parser.add_argument("--checkpoint-restore", type=int, default=1,
                        help="Checkpoint number to restore")
    return parser.parse_args()


def main():
    args = parse_args()

    system, cpu = build_system(args)

    root = Root(full_system=False, system=system)

    if args.checkpoint_dir:
        print(f"Restoring checkpoint from {args.checkpoint_dir}")
        m5.instantiate(args.checkpoint_dir)
    else:
        m5.instantiate()

    exit_event = m5.simulate()
    exit_cause = exit_event.getCause()

    print(f"Exiting @ tick {m5.curTick()} because {exit_cause}")
    print(f"FIM_TOTAL_INSTRUCTIONS: {cpu.totalInsts()}")


if __name__ == "__m5_main__":
    main()
