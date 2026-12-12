# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""
Board-agnostic gem5 system builder.

Reads a FIM board spec YAML and constructs the corresponding gem5 system.
Replaces hardcoded board scripts -- any board that provides a spec file
can be simulated without writing custom Python.

Usage from gem5 config scripts:
    from board_builder import build_system_from_spec
    system, cpu = build_system_from_spec("boards/raspberry_pi_5.yaml", args)
"""

import os
import sys
import yaml

import m5
from m5.objects import *


def load_board_spec(spec_path: str) -> dict:
    """Load and validate a board spec YAML."""
    with open(spec_path) as f:
        spec = yaml.safe_load(f)

    required = ["board", "cpu", "cache", "memory"]
    for key in required:
        if key not in spec:
            raise ValueError(f"Board spec missing required section: '{key}'")

    return spec


def _get_cpu_class(model_name: str):
    """Map CPU model name to gem5 class."""
    mapping = {
        "AtomicSimpleCPU": AtomicSimpleCPU,
        "TimingSimpleCPU": TimingSimpleCPU,
        "MinorCPU": MinorCPU,
        "DerivO3CPU": DerivO3CPU,
    }
    if model_name not in mapping:
        raise ValueError(
            f"Unknown CPU model '{model_name}'. "
            f"Valid: {list(mapping.keys())}"
        )
    return mapping[model_name]


def _build_cache(cache_spec: dict, is_icache: bool = False) -> Cache:
    """Build a cache from spec parameters."""
    cache = Cache(
        size=cache_spec.get("size", "32kB"),
        assoc=cache_spec.get("assoc", 4),
        tag_latency=cache_spec.get("tag_latency", 2),
        data_latency=cache_spec.get("data_latency", 2),
        response_latency=cache_spec.get("response_latency", 2),
        mshrs=cache_spec.get("mshrs", 4),
        tgts_per_mshr=20,
    )
    if is_icache:
        cache.is_read_only = True
    wb = cache_spec.get("write_buffers")
    if wb is not None:
        cache.write_buffers = wb
    return cache


def build_system_from_spec(spec_path: str, cmd: str, mem_override: str = None, args=None):
    """Build a complete gem5 system from a board spec file.

    Args:
        spec_path: Path to board spec YAML.
        cmd: Path to benchmark ELF binary.
        mem_override: Override memory size (e.g. "256MB" for SE mode).
        args: Optional parsed argparse namespace. When provided and
              ``args.mem_backend`` differs from ``gem5_builtin``, the
              factory in fim_system._build_mem_ctrl overrides the
              board's DRAM type.

    Returns:
        Tuple of (system, cpu, spec_dict).
    """
    spec = load_board_spec(spec_path)

    cpu_spec = spec["cpu"]
    cache_spec = spec["cache"]
    mem_spec = spec["memory"]

    # System
    system = System()
    system.clk_domain = SrcClockDomain(
        clock=cpu_spec.get("clock", "1GHz"),
        voltage_domain=VoltageDomain(voltage=cpu_spec.get("voltage", "1.0V")),
    )

    cpu_model = cpu_spec.get("model", "TimingSimpleCPU")
    is_atomic = cpu_model == "AtomicSimpleCPU"
    system.mem_mode = "atomic" if is_atomic else "timing"

    mem_size = mem_override or mem_spec.get("size", "256MB")
    system.mem_ranges = [AddrRange(mem_size)]

    # Cache line size
    system.cache_line_size = cache_spec.get("line_size", 64)

    # CPU
    CpuClass = _get_cpu_class(cpu_model)
    system.cpu = CpuClass()
    system.cpu.createInterruptController()

    # Configure O3 pipeline if specified
    if cpu_model == "DerivO3CPU" and "pipeline" in cpu_spec:
        pipe = cpu_spec["pipeline"]
        if "fetch_width" in pipe:
            system.cpu.fetchWidth = pipe["fetch_width"]
        if "decode_width" in pipe:
            system.cpu.decodeWidth = pipe["decode_width"]
        if "dispatch_width" in pipe:
            system.cpu.dispatchWidth = pipe["dispatch_width"]
        if "issue_width" in pipe:
            system.cpu.issueWidth = pipe["issue_width"]
        if "commit_width" in pipe:
            system.cpu.commitWidth = pipe["commit_width"]
        if "rob_entries" in pipe:
            system.cpu.numROBEntries = pipe["rob_entries"]
        if "iq_entries" in pipe:
            system.cpu.numIQEntries = pipe["iq_entries"]
        if "lq_entries" in pipe:
            system.cpu.LQEntries = pipe["lq_entries"]
        if "sq_entries" in pipe:
            system.cpu.SQEntries = pipe["sq_entries"]
        if "num_phys_int_regs" in pipe:
            system.cpu.numPhysIntRegs = pipe["num_phys_int_regs"]
        if "num_phys_float_regs" in pipe:
            system.cpu.numPhysFloatRegs = pipe["num_phys_float_regs"]

    # Memory bus
    system.membus = SystemXBar()

    # Cache hierarchy
    if not is_atomic and cache_spec.get("l1i", {}).get("size"):
        l1i_spec = cache_spec["l1i"]
        l1d_spec = cache_spec["l1d"]

        system.cpu.icache = _build_cache(l1i_spec, is_icache=True)
        system.cpu.dcache = _build_cache(l1d_spec)

        # L2
        l2_spec = cache_spec.get("l2", {})
        l2_enabled = l2_spec.get("enabled", False)

        # L3
        l3_spec = cache_spec.get("l3", {})
        l3_enabled = l3_spec.get("enabled", False)

        if l2_enabled:
            system.l2bus = L2XBar()
            system.l2cache = _build_cache(l2_spec)

            # Connect L1 -> L2 bus
            system.cpu.icache.cpu_side = system.cpu.icache_port
            system.cpu.dcache.cpu_side = system.cpu.dcache_port
            system.cpu.icache.mem_side = system.l2bus.cpu_side_ports
            system.cpu.dcache.mem_side = system.l2bus.cpu_side_ports

            if l3_enabled:
                system.l3bus = L2XBar()
                system.l3cache = _build_cache(l3_spec)
                # L2 -> L3 bus -> membus
                system.l2cache.cpu_side = system.l2bus.mem_side_ports
                system.l2cache.mem_side = system.l3bus.cpu_side_ports
                system.l3cache.cpu_side = system.l3bus.mem_side_ports
                system.l3cache.mem_side = system.membus.cpu_side_ports
            else:
                # L2 -> membus
                system.l2cache.cpu_side = system.l2bus.mem_side_ports
                system.l2cache.mem_side = system.membus.cpu_side_ports
        else:
            # No L2: L1 -> membus
            system.cpu.icache.cpu_side = system.cpu.icache_port
            system.cpu.dcache.cpu_side = system.cpu.dcache_port
            system.cpu.icache.mem_side = system.membus.cpu_side_ports
            system.cpu.dcache.mem_side = system.membus.cpu_side_ports
    else:
        # Atomic or no caches: direct to membus
        system.cpu.icache_port = system.membus.cpu_side_ports
        system.cpu.dcache_port = system.membus.cpu_side_ports

    # Memory controller - the --mem-backend dispatch overrides board's DRAM choice
    mem_backend = getattr(args, "mem_backend", "gem5_builtin") if args is not None else "gem5_builtin"
    if mem_backend != "gem5_builtin":
        # Defer to the factory in fim_system; keeps dispatch single-sourced
        from fim_system import _build_mem_ctrl  # type: ignore
        system.mem_ctrl = _build_mem_ctrl(args, system.mem_ranges[0])
    else:
        # Legacy board-DRAM-type path (preserves existing campaign behaviour)
        system.mem_ctrl = MemCtrl()
        dram_type = mem_spec.get("type", "DDR3_1600_8x8")
        dram_classes = {
            "DDR3_1600_8x8": DDR3_1600_8x8,
            "DDR4_2400_16x4": DDR4_2400_16x4,
        }
        DramClass = dram_classes.get(dram_type, DDR3_1600_8x8)
        system.mem_ctrl.dram = DramClass()
        system.mem_ctrl.dram.range = system.mem_ranges[0]
    system.mem_ctrl.port = system.membus.mem_side_ports

    # System port
    system.system_port = system.membus.cpu_side_ports

    # Workload (SE mode), the same on every host (fim_system.benchmark_process)
    from fim_system import benchmark_process
    process, exe = benchmark_process(cmd, bool(getattr(args, "guest_output", False)))
    system.cpu.workload = process
    system.cpu.createThreads()
    system.workload = SEWorkload.init_compatible(exe)

    return system, system.cpu, spec


def get_injection_targets(spec: dict) -> dict:
    """Extract available injection targets from board spec.

    Returns dict of {target_type: {enabled: bool, details: ...}}.
    """
    targets = spec.get("injection_targets", {})
    result = {}

    for target_type in ["register", "cache", "memory", "dram"]:
        info = targets.get(target_type, {})
        result[target_type] = {
            "enabled": info.get("enabled", False),
        }
        if target_type == "cache":
            result[target_type]["levels"] = info.get("levels", [])
        if target_type == "dram":
            result[target_type]["ecc_available"] = info.get("ecc_available", False)

    return result
