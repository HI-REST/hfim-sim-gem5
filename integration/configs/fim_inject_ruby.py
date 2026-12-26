# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""
fim_inject_ruby.py - Ruby coherence variant of fim_inject.

Boots a multi-CPU RISC-V SE-mode system whose memory hierarchy
is gem5's Ruby framework (MESI_Two_Level by default). Wires the
FIMController to system.ruby so ruby_{mshr,tbe,directory,
message_buffer} target_types reach real coherence state via the
RubySystem accessor (vendor patch in
gem5/src/mem/ruby/system/RubySystem.hh) and
AbstractController's public functional* hooks.

Why a separate script (vs. a --ruby flag on fim_inject.py):
classic-cache build and Ruby build are SEPARATE gem5.opt binaries
(build/RISCV/gem5.opt vs build/RISCV_MESI_Two_Level/gem5.opt) and
the Python config has to match the binary. Sharing the entry
point would mean runtime if-Ruby-then-X branches in every
function. Cleaner to ship two scripts that share the small
common helpers (parse_args, build_system) via fim_system.py.

Hard requirements:
- Must run under a gem5.opt built with --protocol=MESI_Two_Level
  (gem5/build_opts/RISCV_MESI_Two_Level; see integration/BUILD.md).
- args.num_cpus must be >= 2. Single-CPU Ruby is technically
  legal but coherence traffic is zero, so injection lands on
  dead state.
"""

import os
import sys

import m5
from m5.objects import *  # noqa: F401,F403  (gem5 idiom)
from m5.util import addToPath

# Add gem5's stock configs/ to path so we can import common + ruby.
# We derive the path from the gem5.opt binary's parent layout
# (build/<flavour>/gem5.opt -> ../../configs/) rather than hard-coding,
# because the binary runs under docker with different host vs container
# paths (host: ~/nv-gem5; container: /work/nv-gem5).
# Env override wins.
def _resolve_gem5_configs():
    override = os.environ.get("FIM_GEM5_CONFIGS")
    if override and os.path.isdir(os.path.join(override, "common")):
        return override
    # sys.argv[0] is the script path; gem5 binary lives elsewhere.
    # Walk known candidates - the docker mount + the host layout +
    # whatever m5.options carries.
    _here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (
        # hfim-sim-gem5 package layout: <root>/integration/configs/<this>
        # next to <root>/gem5/configs (image and native install alike)
        os.path.normpath(os.path.join(_here, "..", "..", "gem5", "configs")),
        "/work/nv-gem5/configs",        # legacy docker mount
        "~/nv-gem5/configs",  # legacy host
    ):
        if os.path.isdir(os.path.join(candidate, "common")):
            return candidate
    # Derive from this file's location. The FIM repo carries
    # its own vendored tree, and docker_hostbin mode bind-mounts it at
    # the identical path inside the runtime container - so
    # <repo>/vendor/nv-gem5/configs resolves in both worlds.
    here = os.path.dirname(os.path.abspath(__file__))
    repo = os.path.abspath(os.path.join(here, "..", ".."))
    vendored = os.path.join(repo, "vendor", "nv-gem5", "configs")
    if os.path.isdir(os.path.join(vendored, "common")):
        return vendored
    raise RuntimeError(
        "fim_inject_ruby: cannot locate gem5 configs/ directory. "
        "Set FIM_GEM5_CONFIGS=/path/to/nv-gem5/configs."
    )

_GEM5_CONFIGS_PATH = _resolve_gem5_configs()
addToPath(_GEM5_CONFIGS_PATH)

# Make our own configs/ importable too (fim_system, FIMController).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from common import Options  # noqa: E402  (post-addToPath import)
from ruby import Ruby  # noqa: E402


def parse_args():
    """Reuse fim_inject's parser, then layer Ruby + ruby_* options
    on top. fim_inject's parser is already an ArgumentParser instance
    that we can extend before parse_args() is called.

    The right pattern would be to refactor fim_inject.parse_args
    to return the parser pre-parse. As a transitional measure we
    re-parse with a fresh parser that mirrors the classic one and
    adds Ruby args; this duplicates surface but keeps the change
    surgical.
    """
    import argparse

    parser = argparse.ArgumentParser(
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        description=(
            "FIM Ruby-coherence injection runner. "
            "Requires a gem5.opt built with --protocol=MESI_Two_Level."
        ),
    )

    # Pull in gem5's stock options FIRST so we know which names to
    # avoid redeclaring. --num-cpus, --mem-size, --sys-clock,
    # --mem-type, etc. all come from here.
    Options.addNoISAOptions(parser)
    Ruby.define_options(parser)

    # FIM-specific args. Anything that overlaps with Options has been
    # stripped; we use the Options value directly (args.num_cpus,
    # args.mem_size, ...).
    parser.add_argument("--cmd", required=True,
                        help="Workload ELF path")
    from fim_system import add_guest_output_arg
    add_guest_output_arg(parser)
    parser.add_argument("--cpu-type", type=str, default="TimingSimpleCPU",
                        choices=["TimingSimpleCPU", "MinorCPU", "DerivO3CPU"],
                        help="CPU model. Ruby works with Timing, Minor "
                             "and O3; AtomicSimpleCPU bypasses caches "
                             "and is not useful here.")
    parser.add_argument("--cpu-clock", type=str, default=None,
                        help="Clock of the CPUs (default: --sys-clock)")
    parser.add_argument("--fault-type", type=str, default="ruby_mshr")
    parser.add_argument("--fault-target", type=str, default="")
    parser.add_argument("--fault-mask", type=lambda s: int(s, 0),
                        default=0)
    # Bytes a memory fault reads and writes (memory_access_size); 0 keeps
    # the legacy widths. Only a memory fault reads it.
    parser.add_argument("--fault-size", type=int, default=0,
                        choices=[0, 1, 2, 4, 8])
    parser.add_argument("--fault-model", type=str, default="bit_flip")
    parser.add_argument("--fault-persistence", type=str,
                        default="transient")
    parser.add_argument("--inject-at-instr", type=int, default=0)
    parser.add_argument("--warmup-instr", type=int, default=0)
    parser.add_argument("--max-ticks", type=int, default=0)
    parser.add_argument("--injection-report", type=str, default="")
    parser.add_argument("--state-dump", type=str, default="")
    parser.add_argument("--observable-vars", type=str, default="")
    parser.add_argument("--dump-cache-dirty", action="store_true")
    parser.add_argument("--fim-init-addr",
                        type=lambda s: int(s, 0), default=0)
    parser.add_argument("--fim-exit-addr",
                        type=lambda s: int(s, 0), default=0)

    # Ruby-specific.
    parser.add_argument("--ruby-target-addr",
                        type=lambda s: int(s, 0), default=0,
                        help="VA whose TBE/MessageBuffer state the "
                             "ruby_* injector should flip. Typically "
                             "the shared-variable address in "
                             "coherence_pingpong.")

    # Swallow the classic checkpoint args that gem5_controller.py
    # emits unconditionally; SE-mode Ruby boots fresh.
    parser.add_argument("--checkpoint-dir", type=str, default="",
                        help="(Ignored on Ruby path; SE-mode boots fresh.)")
    parser.add_argument("--checkpoint-restore", type=int, default=0,
                        help="(Ignored on Ruby path.)")
    # The cache geometry hfim passes, spelled as for fim_inject.py.
    # Each shares its dest with gem5's own option (--l1d_size,
    # --cacheline_size, ...), which MESI_Two_Level reads to size its L1
    # and L2 controllers, so the geometry reaches the protocol; gem5's
    # option, defined first, keeps its default. The protocol always has
    # its L2: there is no "no L2" here.
    parser.add_argument("--cacheline-size", type=int,
                        help="Cache line size in bytes (gem5's --cacheline_size)")
    for level in ("l1i", "l1d", "l2"):
        parser.add_argument(f"--{level}-size", type=str,
                            help=f"{level} size (gem5's --{level}_size)")
        parser.add_argument(f"--{level}-assoc", type=int,
                            help=f"{level} associativity (gem5's --{level}_assoc)")

    # Use parse_known_args so any further pass-through flags the
    # campaign layer adds in the future don't break the Ruby script.
    args, unknown = parser.parse_known_args()
    if unknown:
        print(f"fim_inject_ruby.py: ignoring unknown args: {unknown}")

    if args.num_cpus < 2:
        print("WARNING: num_cpus<2 means zero coherence traffic; "
              "ruby_* injection will land on dead state.")

    valid_ruby = {"ruby_mshr", "ruby_tbe",
                  "ruby_directory", "ruby_message_buffer"}
    if args.fault_type not in valid_ruby:
        print(f"WARNING: fault_type={args.fault_type!r} is not a "
              f"ruby_* target. fim_inject_ruby.py is designed for "
              f"coherence-subsystem injection; classic register/"
              f"cache/memory faults should use fim_inject.py.")

    return args


def build_ruby_system(args):
    """Build a multi-CPU RISC-V SE-mode system with a RubySystem
    coherence backbone. Mirrors gem5's ruby_mem_test.py boot
    sequence but with real CPUs running args.cmd as the workload.
    """
    cpu_class = {
        "TimingSimpleCPU": TimingSimpleCPU,
        "MinorCPU": MinorCPU,
        "DerivO3CPU": DerivO3CPU,
    }[args.cpu_type]

    cpus = [cpu_class(cpu_id=i) for i in range(args.num_cpus)]
    for cpu in cpus:
        cpu.createInterruptController()

    # mem_range starts at 0x0 to cover both Linux SE-mode binaries
    # (which load at 0x10000 and grow up) and bare-metal binaries
    # built with our SDK linker (which link at 0x80000000). 512MB+
    # is enough for either layout.
    system = System(
        cpu=cpus,
        clk_domain=SrcClockDomain(
            clock=args.sys_clock,
            voltage_domain=VoltageDomain(voltage=args.sys_voltage),
        ),
        mem_ranges=[AddrRange(start=0x0, size=args.mem_size)],
    )
    system.mem_mode = "timing"
    # The CPUs run at the board's clock when hfim passes one (the
    # same --cpu-clock as fim_system.py); Ruby keeps --ruby-clock.
    if args.cpu_clock:
        system.cpu_clk_domain = SrcClockDomain(
            clock=args.cpu_clock,
            voltage_domain=system.clk_domain.voltage_domain,
        )
        for cpu in cpus:
            cpu.clk_domain = system.cpu_clk_domain

    # Ruby create_system needs the system + cpus.
    Ruby.create_system(args, False, system, cpus=cpus)

    # Ruby clock domain (mirrors ruby_mem_test pattern).
    system.ruby.clk_domain = SrcClockDomain(
        clock=args.ruby_clock,
        voltage_domain=system.clk_domain.voltage_domain,
    )

    # Wire each CPU to its sequencer.
    assert len(cpus) == len(system.ruby._cpu_ports), (
        f"Ruby allocated {len(system.ruby._cpu_ports)} sequencers "
        f"but we have {len(cpus)} CPUs.")
    for cpu, seq in zip(cpus, system.ruby._cpu_ports):
        cpu.icache_port = seq.in_ports
        cpu.dcache_port = seq.in_ports

    # Workload: run args.cmd on cpu0. Other CPUs run the same binary
    # for thread parallelism in SE mode. The process and its path are the
    # same on every host (fim_system.benchmark_process).
    from fim_system import benchmark_process
    process, exe = benchmark_process(args.cmd, args.guest_output)
    for cpu in cpus:
        cpu.workload = process
        cpu.createThreads()
    system.workload = SEWorkload.init_compatible(exe)

    return system, cpus[0]


def main():
    args = parse_args()
    system, cpu0 = build_ruby_system(args)

    # Parse observable variables (same format as fim_inject.py).
    obs_addrs, obs_sizes, obs_names = [], [], []
    if args.observable_vars:
        for var_spec in args.observable_vars.split(","):
            parts = var_spec.strip().split(":")
            if len(parts) == 3:
                obs_names.append(parts[0])
                obs_addrs.append(int(parts[1], 0))
                obs_sizes.append(int(parts[2], 0))

    # FIMController instance. ruby_system + ruby_target_addr are
    # the Ruby additions; everything else mirrors fim_inject.
    system.fim_controller = FIMController(  # noqa: F405
        manager=cpu0,
        cpu=cpu0,
        ruby_system=system.ruby,
        ruby_target_addr=args.ruby_target_addr,
        fault_type=args.fault_type,
        target_name=args.fault_target,
        fault_mask=args.fault_mask,
        fault_size=args.fault_size,
        fault_model=args.fault_model,
        inject_at_instruction=args.inject_at_instr,
        warmup_instructions=args.warmup_instr,
        fault_persistence=args.fault_persistence,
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

    # nvm_tags needs the NVMainMemory handle (the directory's
    # backing store created by Ruby.create_system). Every other fault
    # type needs the memory too: the C++ dumpState() guards the
    # observable-variables block with `!observableAddrs.empty() && mem`,
    # so without it a ruby_* injection dumps no variables and the
    # classifier cannot tell masked from sdc. Wire the backing store for
    # every fault type; nvm_tags keeps its hard NVMainMemory requirement.
    mem_ctrls = getattr(system, "mem_ctrls", None) or []
    nvmain_handle = next(
        (c for c in mem_ctrls if isinstance(c, NVMainMemory)), None)
    if args.fault_type == "nvm_tags":
        if nvmain_handle is None:
            raise RuntimeError(
                "nvm_tags requires an NVMainMemory instance in "
                f"system.mem_ctrls (got {[type(c).__name__ for c in mem_ctrls]})")
        system.fim_controller.memory = nvmain_handle
    else:
        # The memory Param is typed AbstractMemory; a mem_ctrls entry may be
        # a MemCtrl wrapper whose AbstractMemory lives at .dram (same shape
        # fim_inject.py handles). Pick the first real AbstractMemory.
        backing = nvmain_handle
        if backing is None:
            for _c in mem_ctrls:
                if isinstance(_c, AbstractMemory):  # noqa: F405
                    backing = _c
                    break
                _d = getattr(_c, "dram", None)
                if isinstance(_d, AbstractMemory):  # noqa: F405
                    backing = _d
                    break
        if backing is not None:
            system.fim_controller.memory = backing

    root = Root(full_system=False, system=system)  # noqa: F405
    m5.instantiate()

    # SMP under SE: Process::initState() (src/sim/process.cc)
    # activates ONLY contextIds[0]; every other CPU the Process is
    # assigned to stays HALTED until the workload issues clone(), which is
    # how gem5 SE brings up a second context (src/sim/syscall_emul.hh
    # doClone: System::threads.findFree() -> shared page table -> copy
    # regs -> set sp -> activate). It cannot be done from here: neither
    # System nor BaseCPU exports a thread-context handle to Python
    # (`system.threads[1:]` raises AttributeError right after
    # instantiate). The multi-hart workload therefore spawns its own
    # secondary context with clone() from hart 0 and dispatches
    # on the clone return value (the child's contextId is what mhartid
    # would read; M-mode CSRs are illegal in SE's U-mode). See
    # benchmarks/pingpong/main.c in hfim-template-nezha-c906-gem5.

    print(f"FIM Ruby Injection Run: {args.cmd}")
    print(f"  fault_type={args.fault_type} "
          f"target_addr=0x{args.ruby_target_addr:x} "
          f"mask=0x{args.fault_mask:x} "
          f"at_instr={args.inject_at_instr} "
          f"num_cpus={args.num_cpus}")

    max_ticks = args.max_ticks if args.max_ticks > 0 else m5.MaxTick
    exit_event = m5.simulate(max_ticks)
    exit_cause = exit_event.getCause()

    print(f"Exiting @ tick {m5.curTick()} because {exit_cause}")
    print(f"FIM_EXIT_CAUSE: {exit_cause}")
    print(f"FIM_TOTAL_INSTRUCTIONS: {cpu0.totalInsts()}")
    # Per-hart retired counts so a multi-CPU run shows on its
    # face whether the secondary context ever ran. Single-CPU output is
    # unchanged.
    if args.num_cpus > 1:
        for i, c in enumerate(system.cpu):
            print(f"FIM_CPU{i}_INSTRUCTIONS: {c.totalInsts()}")

    # Stats dump (same teardown-safety pattern as fim_inject.py).
    m5.stats.dump()

    # Write the state dump now, as fim_inject.py does: it is a C++ exit
    # callback, and the SE teardown can crash before gem5's atexit handler
    # calls it. doExitCleanup empties the callback list, so that handler
    # finds nothing left to run.
    import _m5.core
    _m5.core.doExitCleanup()


if __name__ == "__m5_main__":
    main()
