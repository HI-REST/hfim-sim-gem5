# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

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
    # Observable capture + computation-window anchors for
    # golden runs. The golden needs an FIMController too (enabled=False
    # so no injection happens) so dumpState produces the reference
    # observable_state.json AND the fim_init / fim_exit committed-inst
    # snapshots the campaign layer needs to bound random draws.
    parser.add_argument("--state-dump", type=str, default="",
                        help="Path to write JSON state dump (reference + anchors)")
    parser.add_argument("--observable-vars", type=str, default="",
                        help="Observable variables as name:addr:size,... (hex addrs)")
    parser.add_argument("--fim-init-addr", type=lambda s: int(s, 0), default=0,
                        help="VA of fim_init symbol (0 = disable probe)")
    parser.add_argument("--fim-exit-addr", type=lambda s: int(s, 0), default=0,
                        help="VA of fim_exit symbol (0 = disable probe)")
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

    # Install FIMController in observation-only mode when
    # the campaign layer asked for a state dump or window anchors.
    # enabled=False keeps the injection path inactive; the probes
    # still fire and dumpState() runs at exit.
    if args.state_dump or args.fim_init_addr or args.fim_exit_addr:
        obs_addrs, obs_sizes, obs_names = [], [], []
        if args.observable_vars:
            for var_spec in args.observable_vars.split(","):
                parts = var_spec.strip().split(":")
                if len(parts) == 3:
                    obs_names.append(parts[0])
                    obs_addrs.append(int(parts[1], 0))
                    obs_sizes.append(int(parts[2], 0))
        system.fim_controller = FIMController(
            manager=cpu,
            cpu=cpu,
            fault_type="register",     # benign placeholder; not used
            target_name="x0",          # benign placeholder; not used
            fault_mask=0,
            fault_model="bit_flip",
            inject_at_instruction=0,
            warmup_instructions=0,
            enabled=False,             # OBSERVATION ONLY
            output_file="",            # no injection report
            state_dump_file=args.state_dump,
            observable_addrs=obs_addrs,
            observable_sizes=obs_sizes,
            observable_names=obs_names,
            dump_registers=bool(args.state_dump),
            dump_cache_dirty=False,
            fim_init_addr=args.fim_init_addr,
            fim_exit_addr=args.fim_exit_addr,
        )
        # Wire FIMController to the DRAM so the observable
        # variables block in state_dump.json is populated. Without this
        # wiring `mem` is null, fim_controller.cc:1015 skips the
        # variables block, and the bridge writes an empty
        # observable_state.json. Mirror fim_inject.py:181.
        if args.observable_vars:
            if hasattr(system.mem_ctrl, "dram"):
                system.fim_controller.memory = system.mem_ctrl.dram
            else:
                system.fim_controller.memory = system.mem_ctrl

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

    # Write the state dump now, as fim_inject.py does: it is a C++ exit
    # callback, and the SE teardown can crash before gem5's atexit handler
    # calls it. doExitCleanup empties the callback list, so that handler
    # finds nothing left to run.
    import _m5.core
    _m5.core.doExitCleanup()


if __name__ == "__m5_main__":
    main()
