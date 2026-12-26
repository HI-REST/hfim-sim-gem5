# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""
gem5 injection run configuration for FIM.

Restores from a golden checkpoint, configures FIMController SimObject
with fault parameters, and runs to completion. The FIMController injects
the fault at the specified instruction count.

Usage:
    gem5.opt --outdir=results/inj_0001 fim_inject.py \
        --cmd=quicksort_dmr \
        --cpu-type=AtomicSimpleCPU \
        --checkpoint-dir=golden/checkpoints \
        --checkpoint-restore=1 \
        --fault-type=register \
        --fault-target=a0 \
        --fault-model=bit_flip \
        --fault-mask=1 \
        --inject-at-instr=5000 \
        --injection-report=results/inj_0001/injection_report.json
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
    parser = argparse.ArgumentParser(description="FIM injection run for gem5")
    parser.add_argument("--board", type=str, default=None,
                        help="Path to board spec YAML (replaces --cpu-type, --mem-size, cache args)")
    add_common_args(parser)

    # Checkpoint
    parser.add_argument("--checkpoint-dir", type=str, default="",
                        help="Path to golden checkpoint directory (optional - "
                             "if empty, gem5 starts from a fresh SE-mode init)")
    parser.add_argument("--checkpoint-restore", type=int, default=1,
                        help="Checkpoint number to restore (default: 1)")

    # Fault parameters
    parser.add_argument("--fault-type", type=str, required=True,
                        choices=["register", "cache", "memory", "dram",
                                 "phys_reg", "rename_map", "rob", "lsq",
                                 "branch_pred", "cache_tag",
                                 "cache_tag_parity",
                                 "coherence", "tlb"],
                        help="Fault target type (includes Tier 3 ultra targets)")
    parser.add_argument("--fault-target", type=str, required=True,
                        help="Target: register name (a0, sp) or cache level (l1d)")
    parser.add_argument("--fault-model", type=str, default="bit_flip",
                        choices=["bit_flip", "stuck_at_0", "stuck_at_1"],
                        help="Fault model")
    parser.add_argument("--fault-mask", type=lambda s: int(s, 0), default=0,
                        help="Bit mask for fault (0 = random single bit). "
                             "Accepts decimal or 0x-prefixed hex.")
    parser.add_argument("--fault-size", type=int, default=0,
                        choices=[0, 1, 2, 4, 8],
                        help="Bytes a memory fault reads and writes: the "
                             "campaign's memory_access_size. 0 keeps 8 bytes "
                             "at the target and 1 with the random-DRAM fallback.")
    parser.add_argument("--inject-at-instr", type=int, default=0,
                        help="Instruction count at which to inject fault")
    parser.add_argument("--warmup-instr", type=int, default=1000,
                        help="Warmup instructions after checkpoint restore")
    parser.add_argument("--fault-persistence", type=str, default="transient",
                        choices=["transient", "permanent"],
                        help="Fault persistence: transient (one-shot) or permanent")
    parser.add_argument("--dram-error-model", type=str, default="none",
                        choices=["none", "single_bit", "multi_bit", "row", "retention"],
                        help="DRAM error model for fault-type=dram")
    parser.add_argument("--dram-mbu-count", type=int, default=2,
                        help="Number of bits for multi_bit DRAM model")
    parser.add_argument("--dram-row-size", type=int, default=8192,
                        help="DRAM row size in bytes for row-hammer model "
                             "(required when --dram-error-model=row)")
    parser.add_argument("--dram-ecc", action="store_true",
                        help="Enable ECC simulation (SECDED)")
    parser.add_argument("--dram-seed", type=int, default=0,
                        help="Seed of the DRAM injector's draws (address, "
                             "bits); 0 = seed from --inject-at-instr")
    # Cache ECC. Default off, so a command line without it runs exactly
    # as it would without the ECC model.
    parser.add_argument("--cache-ecc", action="store_true",
                        help="Enable cache ECC simulation (SECDED on data)")
    parser.add_argument("--cache-ecc-scope", type=str, default="data",
                        choices=["data", "tag", "both"],
                        help="Cache ECC scope (only 'data' is wired today; "
                             "tag/both are reserved)")
    # Check-bit (parity) injection. Targets the SRAM cells
    # holding ECC check bits rather than data bits. Used by
    # ecc_parity_l1d / ecc_parity_l1i / ecc_parity_l2 fault types.
    parser.add_argument("--check-bit-fault", action="store_true",
                        help="Inject into ECC check bits")
    # Per-level ECC policy. Three flags, each accepts
    # parity | secded | none. fim_inject picks the one matching the
    # injected level and passes it through to FIMController.
    for level in ("l1d", "l1i", "l2"):
        parser.add_argument(
            f"--cache-ecc-policy-{level}", type=str, default="",
            choices=["", "parity", "secded", "none"],
            help=f"ECC policy for {level}",
        )
    parser.add_argument("--max-ticks", type=int, default=0,
                        help="Maximum simulation ticks (0 = unlimited)")
    parser.add_argument("--injection-report", type=str, default="",
                        help="Path to write JSON injection report")
    parser.add_argument("--state-dump", type=str, default="",
                        help="Path to write JSON state dump (registers, variables, cache)")
    parser.add_argument("--observable-vars", type=str, default="",
                        help="Observable variables as name:addr:size,... (hex addrs)")
    parser.add_argument("--dump-cache-dirty", action="store_true",
                        help="Include dirty cache lines in state dump")
    # Computation-window anchors (fim_init / fim_exit PC).
    # Resolved by the Python campaign layer from the ELF symbol table.
    # 0 disables the probe.
    parser.add_argument("--fim-init-addr", type=lambda s: int(s, 0), default=0,
                        help="VA of fim_init symbol (0 = disable probe)")
    parser.add_argument("--fim-exit-addr", type=lambda s: int(s, 0), default=0,
                        help="VA of fim_exit symbol (0 = disable probe)")
    # Per-set/way cache targeting. -1 = let C++ pick a random
    # valid block. The FIMController SimObject declares
    # cache_set/cache_way and the C++ honours them via
    # BaseTags::findBlockBySetAndWay.
    parser.add_argument("--cache-set", type=int, default=-1,
                        help="Target cache set index (-1 = random)")
    parser.add_argument("--cache-way", type=int, default=-1,
                        help="Target cache way index (-1 = random; "
                             "FIMController Param fields)")
    parser.add_argument("--cache-byte", type=int, default=-1,
                        help="Target byte within the line (-1 = random)")
    parser.add_argument("--cache-valid-pick", type=int, default=-1,
                        help="With no set/way: the valid line to hit, modulo "
                             "the valid count (-1 = random)")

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

    # Parse observable variables: "array:0x80001000:65536,errors:0x80020000:4"
    obs_addrs, obs_sizes, obs_names = [], [], []
    if args.observable_vars:
        for var_spec in args.observable_vars.split(","):
            parts = var_spec.strip().split(":")
            if len(parts) == 3:
                obs_names.append(parts[0])
                obs_addrs.append(int(parts[1], 0))
                obs_sizes.append(int(parts[2], 0))

    # Normalize ecc_parity_<level> fault types to the cache
    # injection path BEFORE constructing FIMController (the C++ Param
    # `fault_type` is read at ctor time; rewriting after is a no-op).
    # The mechanism is identical to a cache fault (same shadow-map
    # registration, same block selection); only the is_check_bit flag
    # differs. We rewrite fault_type to "cache" and fault_target to the
    # level so the existing wiring works.
    if args.fault_type.startswith("ecc_parity_") or \
            (args.fault_target or "").startswith("ecc_parity_"):
        src = (args.fault_type if args.fault_type.startswith("ecc_parity_")
               else args.fault_target)
        level = src[len("ecc_parity_"):]
        if level == "dram":
            # No DRAM check bits are modeled. hfim refuses the
            # target at load; a direct run stops here, with no report.
            raise SystemExit("fim_inject: ecc_parity_dram is not a fault "
                             "target (no DRAM check bits are modeled); use "
                             "--fault-type=dram with --dram-ecc")
        args.fault_type = "cache"
        args.fault_target = level
        args.check_bit_fault = True

    # Resolve per-level policy to the single cache_ecc_policy
    # the FIMController sees. fault_target is the cache level at this
    # point ("l1d" / "l1i" / "l2" after the ecc_parity_ rewrite above).
    resolved_policy = ""
    if args.fault_target == "l1d":
        resolved_policy = args.cache_ecc_policy_l1d
    elif args.fault_target == "l1i":
        resolved_policy = args.cache_ecc_policy_l1i
    elif args.fault_target == "l2":
        resolved_policy = args.cache_ecc_policy_l2

    # Create FIMController SimObject
    # manager must point to CPU so probe listeners attach to CPU's ppRetiredInsts
    system.fim_controller = FIMController(
        manager=cpu,
        cpu=cpu,
        fault_type=args.fault_type,
        cache_set=args.cache_set,
        cache_way=args.cache_way,
        cache_byte=args.cache_byte,
        cache_valid_pick=args.cache_valid_pick,
        target_name=args.fault_target,
        fault_mask=args.fault_mask,
        fault_size=args.fault_size,
        fault_model=args.fault_model,
        inject_at_instruction=args.inject_at_instr,
        warmup_instructions=args.warmup_instr,
        fault_persistence=args.fault_persistence,
        dram_error_model=args.dram_error_model,
        dram_multi_bit_count=args.dram_mbu_count,
        dram_row_size=args.dram_row_size,
        dram_ecc_enabled=args.dram_ecc,
        dram_seed=args.dram_seed,
        cache_ecc_enabled=args.cache_ecc,
        cache_ecc_scope=args.cache_ecc_scope,
        check_bit_fault=args.check_bit_fault,
        cache_ecc_policy=resolved_policy,
        enabled=True,
        output_file=args.injection_report,
        state_dump_file=args.state_dump,
        observable_addrs=obs_addrs,
        observable_sizes=obs_sizes,
        observable_names=obs_names,
        dump_registers=bool(args.state_dump),
        dump_cache_dirty=args.dump_cache_dirty,
        fim_init_addr=args.fim_init_addr,
        fim_exit_addr=args.fim_exit_addr,
    )

    # Wire cache target if cache injection requested (includes ultra targets)
    if args.fault_type in ("cache", "cache_tag",
                            "cache_tag_parity",
                            "coherence"):
        # cache_tag_parity has no per-level suffix; default
        # to L1D (the most common parity-protected tag array in C906
        # / Cortex-A class); there are no cache_tag_parity_l1i / _l2
        # variants. cache_tag has no level
        # either and takes the same L1D; without it the controller had
        # no target cache and stopped every cache_tag injection. So does
        # coherence, whose state bits live in the L1D's lines.
        if (args.fault_type in ("cache_tag", "cache_tag_parity", "coherence")
                and args.fault_target == args.fault_type):
            args.fault_target = "l1d"
        cache_map = {}
        if hasattr(cpu, "dcache"):
            cache_map["l1d"] = cpu.dcache
        if hasattr(cpu, "icache"):
            cache_map["l1i"] = cpu.icache
        if hasattr(system, "l2cache"):
            cache_map["l2"] = system.l2cache
        # The dump reads the observable variables as loads would.
        if "l1d" in cache_map:
            system.fim_controller.observe_cache = cache_map["l1d"]

        target_lower = args.fault_target.lower()
        if target_lower in cache_map:
            system.fim_controller.target_cache = cache_map[target_lower]
        else:
            print(f"WARNING: Cache level '{args.fault_target}' not found. "
                  f"Available: {list(cache_map.keys())}")

    # Wire memory target if memory/DRAM injection or observable variables requested.
    # gem5_builtin MemCtrl exposes a `.dram` sub-object; DRAMsim3/NVMain are themselves
    # the dram-level object. Pick whichever the configured backend exposes.
    if args.fault_type in ("memory", "dram") or args.observable_vars:
        if hasattr(system.mem_ctrl, "dram"):
            system.fim_controller.memory = system.mem_ctrl.dram
        else:
            system.fim_controller.memory = system.mem_ctrl

    # Instantiate (with checkpoint restore if specified)
    root = Root(full_system=False, system=system)

    if args.checkpoint_dir:
        print(f"Restoring checkpoint from {args.checkpoint_dir}")
        m5.instantiate(args.checkpoint_dir)
    else:
        m5.instantiate()

    print(f"FIM Injection Run: {args.cmd}")
    print(f"Fault: {args.fault_type} target={args.fault_target} "
          f"model={args.fault_model} mask=0x{args.fault_mask:x} "
          f"at_instr={args.inject_at_instr}")

    # Set max ticks if specified
    max_ticks = args.max_ticks if args.max_ticks > 0 else m5.MaxTick

    # Run simulation
    exit_event = m5.simulate(max_ticks)
    exit_cause = exit_event.getCause()

    print(f"Exiting @ tick {m5.curTick()} because {exit_cause}")
    print(f"FIM_EXIT_CAUSE: {exit_cause}")
    print(f"FIM_TOTAL_INSTRUCTIONS: {cpu.totalInsts()}")

    # Dump stats explicitly before Python tears down. gem5 v23.0.1.0 SE-mode
    # has a known atexit teardown segfault (reproduced on a vanilla gem5
    # SE run) - the implicit dump in Py_FinalizeEx never
    # runs. Calling dump() here guarantees stats.txt is non-empty even when
    # the teardown crashes; the segfault becomes pure post-mortem noise.
    m5.stats.dump()

    # Fire registered C++ exit callbacks NOW, while the interpreter is still
    # alive. FIMController's dumpState() is registered there; without this
    # explicit call it never runs because Py_FinalizeEx segfaults before
    # gem5's atexit handler in m5/simulate.py:189 has a chance to invoke
    # doExitCleanup. Calling it directly bypasses the broken atexit path.
    import _m5.core
    _m5.core.doExitCleanup()


if __name__ == "__m5_main__":
    main()
