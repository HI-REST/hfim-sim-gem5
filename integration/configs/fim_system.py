# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""
Shared gem5 SE-mode system builder for FIM.

Constructs a RISC-V SE-mode system with configurable CPU, caches, and memory.
Used by both fim_golden.py and fim_inject.py.

hfim passes the machine the campaign's board.yaml (or the campaign)
states: --cpu-type, --cpu-clock, --mem-size, --cacheline-size and each
cache level's size and associativity. There is an L2 only when --l2-size
is given: a board without one runs without one, and core says so with
--no-l2 (23.0.3; before, every timing CPU got a 256kB L2 whatever the
board said).
"""

import argparse
import os

import m5
from m5.objects import *
from m5.util import addToPath


GUEST_OUTPUT_OPTION = "--guest-output"


def add_guest_output_arg(parser):
    """The option a core passes to have the program's output written to its
    own files (manifest guest_output). Without it the program writes into
    gem5's console, as in 23.4.0, so a core that does not ask sees what it
    always saw."""
    parser.add_argument(GUEST_OUTPUT_OPTION, dest="guest_output", action="store_true",
                        help="SE: write the program's stdout and stderr to "
                             "guest_stdout.txt and guest_stderr.txt in the outdir "
                             "instead of gem5's console")


def add_common_args(parser):
    """Add common CLI arguments shared by golden and inject configs."""
    parser.add_argument("--cmd", type=str, required=True,
                        help="Path to benchmark ELF binary")
    add_guest_output_arg(parser)
    parser.add_argument("--cpu-type", type=str, default="AtomicSimpleCPU",
                        choices=["AtomicSimpleCPU", "TimingSimpleCPU",
                                 "MinorCPU", "DerivO3CPU"],
                        help="CPU model")
    parser.add_argument("--cpu-clock", type=str, default="1GHz",
                        help="Clock of the CPU and its L1 caches")
    parser.add_argument("--mem-size", type=str, default="256MB",
                        help="Memory size")
    parser.add_argument("--cacheline-size", type=int, default=64,
                        help="Cache line size in bytes")
    parser.add_argument("--l1i-size", type=str, default="32kB")
    parser.add_argument("--l1i-assoc", type=int, default=2)
    parser.add_argument("--l1d-size", type=str, default="32kB")
    parser.add_argument("--l1d-assoc", type=int, default=2)
    parser.add_argument("--l2-size", type=str, default=None,
                        help="L2 size; no L2 unless given")
    parser.add_argument("--l2-assoc", type=int, default=8)
    # hfim says so when the board has no L2: a package older than
    # 23.0.3 rejects the option instead of building its 256kB L2 silently.
    parser.add_argument("--no-l2", action="store_true",
                        help="No L2: the L1s sit on the memory bus")
    # Memory-backend selection
    parser.add_argument(
        "--mem-backend",
        type=str,
        default="gem5_builtin",
        choices=["gem5_builtin", "dramsim3", "nvmain"],
        help="Memory controller backend",
    )
    parser.add_argument(
        "--dramsim3-ini",
        type=str,
        default=None,
        help="Path to DRAMsim3 INI (required when --mem-backend=dramsim3)",
    )
    parser.add_argument(
        "--nvmain-config",
        type=str,
        default=None,
        help="Path to NVMain config (required when --mem-backend=nvmain)",
    )
    return parser


def _build_mem_ctrl(args, mem_range):
    """Factory for the memory controller SimObject.

    Returns a configured controller for
    the chosen ``--mem-backend``. Caller wires the resulting object's
    ``.port`` to ``membus.mem_side_ports``.
    """
    backend = getattr(args, "mem_backend", "gem5_builtin")

    if backend == "gem5_builtin":
        ctrl = MemCtrl()
        ctrl.dram = DDR3_1600_8x8()
        ctrl.dram.range = mem_range
        return ctrl

    if backend == "dramsim3":
        if not args.dramsim3_ini:
            raise ValueError(
                "--mem-backend=dramsim3 requires --dramsim3-ini=<path>"
            )
        try:
            ctrl = DRAMsim3()  # noqa: F821 - provided by gem5 build with ext=dramsim3
        except NameError:
            raise ValueError(
                "DRAMsim3 SimObject not in this gem5 build. "
                "Rebuild gem5 with `scons EXTRAS=<nvmain> ext=dramsim3 ...`."
            )
        ctrl.configFile = args.dramsim3_ini
        ctrl.range = mem_range
        # Point DRAMsim3's stats output at gem5's outdir so dramsim3.json
        # lands next to stats.txt and the producer can read it back.
        # Default filePath is the relative "ext/dramsim3/DRAMsim3/" which
        # does not exist inside our containerized run; without this DRAMsim3
        # falls back to CWD and emits no JSON.
        try:
            import m5  # type: ignore
            ctrl.filePath = m5.options.outdir + "/"
        except Exception:
            pass
        return ctrl

    if backend == "nvmain":
        if not args.nvmain_config:
            raise ValueError(
                "--mem-backend=nvmain requires --nvmain-config=<path>"
            )
        try:
            ctrl = NVMainMemory()  # noqa: F821 - provided by gem5 build with EXTRAS=nv-NVmain
        except NameError:
            raise ValueError(
                "NVMainMemory SimObject not in this gem5 build. "
                "Rebuild gem5 with `scons EXTRAS=/path/to/nv-NVmain ...`."
            )
        # Inject StatsFile pointing into gem5's outdir so NVMainStats.log
        # lands next to stats.txt. NVMain's gem5 glue (Simulators/gem5/
        # nvmain_mem.cc:162) only opens its stats stream when the
        # 'StatsFile' key is present in the config; without that NVMain
        # accumulates stats internally but writes nothing to disk and
        # the endurance producer sees no data.
        try:
            import m5  # type: ignore
            stats_path = m5.options.outdir + "/NVMainStats.log"
            patched = m5.options.outdir + "/nvmain_runtime.config"
            src_text = open(args.nvmain_config).read()
            # Replace any existing StatsFile= or append if absent.
            if "\nStatsFile " in src_text or src_text.startswith("StatsFile "):
                lines = []
                for line in src_text.splitlines():
                    if line.startswith("StatsFile "):
                        line = "StatsFile " + stats_path
                    lines.append(line)
                src_text = "\n".join(lines)
            else:
                src_text = src_text.rstrip() + "\nStatsFile " + stats_path + "\n"
            with open(patched, "w") as fh:
                fh.write(src_text)
            ctrl.config = patched
        except Exception:
            ctrl.config = args.nvmain_config
        ctrl.range = mem_range
        return ctrl

    raise ValueError(f"Unknown mem_backend: {backend}")


# Where a benchmark runs from, the same path on every host.
STAGE = "/tmp/hfim-se"


def staged_executable(path):
    """The ELF, copied to a path that depends only on its content and name:
    <STAGE>-<sha256 prefix>/<name>. gem5 answers the guest's
    readlink("/proc/self/exe") with the real host path of the executable,
    and the C library's startup reads it, so where the repository lay on
    disk changed the instruction count to fim_init (62 instructions between
    a Mac and the server for fibonacci) and the stack with it."""
    import hashlib
    import tempfile
    with open(path, "rb") as f:
        data = f.read()
    stage = f"{STAGE}-{hashlib.sha256(data).hexdigest()[:16]}"
    dest = os.path.join(stage, os.path.basename(path))
    if os.path.isfile(dest):
        with open(dest, "rb") as f:
            if f.read() == data:
                return dest
    os.makedirs(stage, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=stage)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o755)
    os.replace(tmp, dest)       # a run beside this one copies the same bytes
    return dest


# The guest's own output streams, in gem5's outdir, with --guest-output
# (manifest guest_output). gem5's console keeps its banner, the config
# script's lines and gem5's diagnostics; these files hold only what the
# program wrote.
GUEST_STDOUT = "guest_stdout.txt"
GUEST_STDERR = "guest_stderr.txt"


def benchmark_process(path, guest_output=False):
    """The SE process of a benchmark, the same on every host, and the path
    gem5 loads it from (staged_executable). gem5 puts argv and the
    environment on the guest's stack, so argv[0] is the ELF's name and the
    environment is empty; with the host path as argv[0], fibonacci reached
    fim_init 428 instructions apart on two hosts.

    With guest_output (--guest-output), the program's stdout and stderr go
    to GUEST_STDOUT and GUEST_STDERR in the outdir (gem5 resolves a relative
    name there and creates both files when the process is built), not to
    gem5's console, so a run's output can be compared with the golden's
    byte for byte. Without it the process writes into gem5's console, as
    in 23.4.0: a core that predates the option reads the output there."""
    exe = staged_executable(path)
    streams = dict(output=GUEST_STDOUT, errout=GUEST_STDERR) if guest_output else {}
    return Process(cmd=[os.path.basename(path)], executable=exe, env=[],
                   **streams), exe


def build_system(args):
    """Build a RISC-V SE-mode system from parsed arguments.

    Returns:
        (system, cpu) tuple.
    """
    system = System()
    system.clk_domain = SrcClockDomain(clock="1GHz",
                                       voltage_domain=VoltageDomain())
    system.mem_mode = "timing" if args.cpu_type != "AtomicSimpleCPU" else "atomic"
    system.mem_ranges = [AddrRange(args.mem_size)]
    system.cache_line_size = args.cacheline_size

    # CPU
    cpu_class = {
        "AtomicSimpleCPU": AtomicSimpleCPU,
        "TimingSimpleCPU": TimingSimpleCPU,
        "MinorCPU": MinorCPU,
        "DerivO3CPU": DerivO3CPU,
    }[args.cpu_type]

    if args.no_l2 and args.l2_size:
        raise SystemExit("fim_system: --no-l2 and --l2-size disagree")

    system.cpu = cpu_class()
    system.cpu.createInterruptController()
    # The CPU and its L1 caches run at the board's clock, the buses, the
    # L2 and memory at the system's (gem5's se.py layout).
    system.cpu_clk_domain = SrcClockDomain(
        clock=args.cpu_clock, voltage_domain=system.clk_domain.voltage_domain)
    system.cpu.clk_domain = system.cpu_clk_domain

    # Memory bus
    system.membus = SystemXBar()

    # Caches (skip for AtomicSimpleCPU -- it doesn't use them)
    if args.cpu_type != "AtomicSimpleCPU":
        system.cpu.icache = L1ICache(size=args.l1i_size, assoc=args.l1i_assoc)
        system.cpu.dcache = L1DCache(size=args.l1d_size, assoc=args.l1d_assoc)
        system.cpu.icache.connectCPU(system.cpu)
        system.cpu.dcache.connectCPU(system.cpu)
        if args.l2_size:
            system.l2bus = L2XBar()
            system.l2cache = L2Cache(size=args.l2_size, assoc=args.l2_assoc)
            system.cpu.icache.connectBus(system.l2bus)
            system.cpu.dcache.connectBus(system.l2bus)
            system.l2cache.connectCPUSideBus(system.l2bus)
            system.l2cache.connectMemSideBus(system.membus)
        else:
            # No L2: the L1s sit on the memory bus.
            system.cpu.icache.connectBus(system.membus)
            system.cpu.dcache.connectBus(system.membus)
    else:
        # AtomicSimpleCPU connects directly to memory bus
        system.cpu.icache_port = system.membus.cpu_side_ports
        system.cpu.dcache_port = system.membus.cpu_side_ports

    # Memory controller
    # Backend-selectable memory controller
    system.mem_ctrl = _build_mem_ctrl(args, system.mem_ranges[0])
    system.mem_ctrl.port = system.membus.mem_side_ports

    # System port
    system.system_port = system.membus.cpu_side_ports

    # Workload (SE mode)
    process, exe = benchmark_process(args.cmd, args.guest_output)
    system.cpu.workload = process
    system.cpu.createThreads()
    system.workload = SEWorkload.init_compatible(exe)

    return system, system.cpu


# Cache helper classes
class L1ICache(Cache):
    """L1 instruction cache."""
    assoc = 2
    tag_latency = 2
    data_latency = 2
    response_latency = 2
    mshrs = 4
    tgts_per_mshr = 20

    def __init__(self, size="32kB", assoc=2):
        super().__init__()
        self.size = size
        self.assoc = assoc

    def connectCPU(self, cpu):
        self.cpu_side = cpu.icache_port

    def connectBus(self, bus):
        self.mem_side = bus.cpu_side_ports


class L1DCache(Cache):
    """L1 data cache."""
    assoc = 2
    tag_latency = 2
    data_latency = 2
    response_latency = 2
    mshrs = 4
    tgts_per_mshr = 20

    def __init__(self, size="32kB", assoc=2):
        super().__init__()
        self.size = size
        self.assoc = assoc

    def connectCPU(self, cpu):
        self.cpu_side = cpu.dcache_port

    def connectBus(self, bus):
        self.mem_side = bus.cpu_side_ports


class L2Cache(Cache):
    """L2 unified cache."""
    assoc = 8
    tag_latency = 20
    data_latency = 20
    response_latency = 20
    mshrs = 20
    tgts_per_mshr = 12

    def __init__(self, size="256kB", assoc=8):
        super().__init__()
        self.size = size
        self.assoc = assoc

    def connectCPUSideBus(self, bus):
        self.cpu_side = bus.mem_side_ports

    def connectMemSideBus(self, bus):
        self.mem_side = bus.cpu_side_ports
