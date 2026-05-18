"""
gem5 golden run configuration for FIM.

Runs a benchmark to completion in SE mode without faults.
Creates a checkpoint at program exit for injection runs.

Usage:
    gem5.opt --outdir=m5out fim_golden.py \
        --cmd=quicksort_dmr \
        --cpu-type=AtomicSimpleCPU \
        --mem-size=256MB \
        --checkpoint-dir=golden/checkpoints \
        --checkpoint-at-end
"""

import argparse
import os
import sys

import m5
from m5.objects import *

# Add parent directory to path for fim_system import
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fim_system import add_common_args, build_system


def parse_args():
    parser = argparse.ArgumentParser(description="FIM golden run for gem5")
    parser.add_argument("--board", type=str, default=None,
                        help="Path to board spec YAML")
    add_common_args(parser)
    parser.add_argument("--max-insts", type=int, default=0,
                        help="Maximum instructions (0 = run to completion)")
    parser.add_argument("--checkpoint-dir", type=str, default="",
                        help="Directory for checkpoint output")
    parser.add_argument("--checkpoint-at-end", action="store_true",
                        help="Create checkpoint at program exit")
    return parser.parse_args()


def main():
    args = parse_args()

    # Build system -- from board spec or from CLI args
    if args.board:
        from board_builder import build_system_from_spec
        system, cpu, board_spec = build_system_from_spec(
            args.board, args.cmd, mem_override=args.mem_size, args=args,
        )
        print(f"Board: {board_spec['board']['name']} ({board_spec['board']['soc']})")
    else:
        system, cpu = build_system(args)

    # Set max instructions if specified
    if args.max_insts > 0:
        cpu.max_insts_any_thread = args.max_insts

    # Instantiate
    root = Root(full_system=False, system=system)
    m5.instantiate()

    print(f"FIM Golden Run: {args.cmd}")
    print(f"CPU: {args.cpu_type}, Memory: {args.mem_size}")

    # Run simulation
    exit_event = m5.simulate()
    exit_cause = exit_event.getCause()

    print(f"Exiting @ tick {m5.curTick()} because {exit_cause}")

    # Create checkpoint at end if requested
    if args.checkpoint_at_end and args.checkpoint_dir:
        os.makedirs(args.checkpoint_dir, exist_ok=True)
        print(f"Creating checkpoint at {args.checkpoint_dir}")
        m5.checkpoint(args.checkpoint_dir)
        print("Checkpoint created successfully")

    # Print instruction count for FIM
    print(f"FIM_TOTAL_INSTRUCTIONS: {cpu.totalInsts()}")

    # See fim_inject.py - explicit stats dump to survive gem5 v23 SE teardown crash.
    m5.stats.dump()


if __name__ == "__m5_main__":
    main()
