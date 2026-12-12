# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

# An Allwinner D1 (XuanTie C906) board for gem5 full-system bare-metal
# runs: the image is loaded as the board loads it, unchanged.
#
# Memory map (D1 user manual, memory mapping chapter; what the images use):
#   0x02000000  GPIO            register file
#   0x02001000  CCU             register file, PLL lock bit (28) always set
#   0x02050000  timer/watchdog  register file (software_reset writes it)
#   0x02500000  UART0           16550 at a 4-byte stride -> terminal
#   0x10000000  PLIC (64 MB)    register file (no device interrupt is used)
#   0x14000000  CLINT           gem5 Clint, mtime from a 24 MHz RTC
#   0x40000000  DDR3            --mem-size (1 GB on the Nezha)
#
# Used by d1_baremetal.py (a manual run) and by fim_golden_d1.py /
# fim_inject_d1.py (the scripts hfim runs for gem5_platform: d1).

import os
import struct
import sys

import m5
from m5.objects import *

CPU_TYPES = {
    "atomic": "RiscvAtomicSimpleCPU",
    "atomicsimplecpu": "RiscvAtomicSimpleCPU",
    "timing": "RiscvTimingSimpleCPU",
    "timingsimplecpu": "RiscvTimingSimpleCPU",
    "minor": "RiscvMinorCPU",
    "minorcpu": "RiscvMinorCPU",
    "o3": "RiscvO3CPU",
    "o3cpu": "RiscvO3CPU",
    "derivo3cpu": "RiscvO3CPU",
}


def add_board_args(parser):
    """Board options. The cache ones keep the names fim_system.py uses, so
    hfim's cache_config arguments reach this board unchanged."""
    parser.add_argument("--cpu-type", default="MinorCPU")
    parser.add_argument("--cpu-clock", default="1GHz")
    parser.add_argument("--mem-size", default="1GB")
    parser.add_argument("--rtc-frequency", default="24MHz")
    parser.add_argument(
        "--no-caches", dest="caches", action="store_false", help="no L1"
    )
    parser.add_argument("--l1i-size", default="32kB")
    parser.add_argument("--l1i-assoc", type=int, default=2)
    parser.add_argument("--l1d-size", default="32kB")
    parser.add_argument("--l1d-assoc", type=int, default=4)
    parser.add_argument("--cacheline-size", type=int, default=64)
    # The D1 has no L2. Taken so a campaign's cache_config does not stop the
    # run, refused if it asks for one.
    parser.add_argument("--l2-size", default=None)
    parser.add_argument("--l2-assoc", type=int, default=8)
    parser.add_argument("--no-l2", action="store_true")
    parser.add_argument(
        "--no-prefetch", dest="prefetch", action="store_false",
        help="leave out the mhint I/D prefetchers",
    )
    parser.add_argument("--tlb-entries", type=int, default=128)
    return parser


def cpu_class(name):
    key = name.lower()
    if key not in CPU_TYPES:
        fail("d1_board: unknown CPU type %r" % name)
    return getattr(m5.objects, CPU_TYPES[key])


def build_d1_system(args, elf):
    """The board, its CPU and the C906 L1. Returns the System."""
    if args.l2_size and not args.no_l2:
        fail(
            "d1_board: the D1 has no L2; drop l2_size from cache_config"
        )
    CPU = cpu_class(args.cpu_type)
    atomic = CPU is RiscvAtomicSimpleCPU

    system = System()
    system.clk_domain = SrcClockDomain(
        clock="100MHz", voltage_domain=VoltageDomain()
    )
    system.cpu_clk_domain = SrcClockDomain(
        clock=args.cpu_clock, voltage_domain=VoltageDomain()
    )
    system.mem_mode = "atomic" if atomic else "timing"
    system.cache_line_size = args.cacheline_size
    system.mem_ranges = [AddrRange(start=0x40000000, size=args.mem_size)]

    system.workload = RiscvBareMetal(bootloader=elf)

    system.membus = SystemXBar()
    # An address nothing claims gets an error response instead of a gem5
    # fatal: a real access then takes an access fault, and a wrong-path
    # load (MinorCPU issues them, e.g. a load through a register just
    # restored to 0) is squashed with its error.
    system.membus.badaddr_responder = BadAddr(warn_access="warn")
    system.membus.default = system.membus.badaddr_responder.pio
    system.iobus = IOXBar()
    system.system_port = system.membus.cpu_side_ports

    p = system.platform = AllwinnerD1Platform()
    p.terminal = Terminal(outfile="file")
    p.gpio = AllwinnerD1RegFile(pio_addr=0x02000000, pio_size=0x1000)
    p.ccu = AllwinnerD1RegFile(
        pio_addr=0x02001000,
        pio_size=0x1000,
        read_set_mask=1 << 28,
        read_set_below=0x100,
    )
    p.timer = AllwinnerD1RegFile(pio_addr=0x02050000, pio_size=0x1000)
    p.uart0 = AllwinnerD1Uart(pio_addr=0x02500000, device=p.terminal)
    p.plic = AllwinnerD1RegFile(pio_addr=0x10000000, pio_size=0x4000000)
    p.clint = Clint(pio_addr=0x14000000, num_threads=1)
    p.rtc = RiscvRTC(frequency=Frequency(args.rtc_frequency))
    p.clint.int_pin = p.rtc.int_pin

    devices = [p.gpio, p.ccu, p.timer, p.uart0, p.plic, p.clint]
    device_ranges = [AddrRange(d.pio_addr, size=d.pio_size) for d in devices]
    for d in devices:
        d.pio = system.iobus.mem_side_ports
    system.bridge = Bridge(delay="50ns", ranges=device_ranges)
    system.bridge.cpu_side_port = system.membus.mem_side_ports
    system.bridge.mem_side_port = system.iobus.cpu_side_ports

    system.cpu = CPU(clk_domain=system.cpu_clk_domain, cpu_id=0)
    system.cpu.createThreads()
    system.cpu.createInterruptController()
    system.cpu.mmu.pma_checker = PMAChecker(uncacheable=device_ranges)

    # C906 TLB: 10-entry I and D uTLBs over a shared 128-entry 2-way jTLB
    # (C906 manual 5.2.2). gem5 has one fully associative TLB per side;
    # each gets the jTLB's 128 entries.
    system.cpu.mmu.itb.size = args.tlb_entries
    system.cpu.mmu.dtb.size = args.tlb_entries

    if args.caches:
        # The C906 L1 (C906 R1S0 user manual, ch. 7; sizes from the D1 user
        # manual 2.2.1, 32 KB + 32 KB): I-cache 2-way, D-cache 4-way,
        # 64-byte lines, FIFO replacement, both VIPT (gem5 indexes
        # physically; with 4 KB pages and 8 KB per way the index uses one
        # VA bit, the same as the PA bit under an identity mapping). The
        # D-cache is write-back: MHCR.WB is wired to 1 (manual 16.1.7.2;
        # openc906 aq_cp0_ext_csr.v `assign wb = 1'b1;`), and mhcr = 0x77
        # sets write-allocate, which is gem5's classic cache.
        class L1(Cache):
            tag_latency = 1
            data_latency = 1
            response_latency = 1
            mshrs = 4
            tgts_per_mshr = 8

        icache = L1(
            size=args.l1i_size,
            assoc=args.l1i_assoc,
            is_read_only=True,
            writeback_clean=False,
            replacement_policy=FIFORP(),
        )
        dcache = L1(
            size=args.l1d_size,
            assoc=args.l1d_assoc,
            replacement_policy=FIFORP(),
        )
        if args.prefetch:
            # mhint = 0x104: IPLD (bit 8) and DPLD (bit 2) on, D_DIS = 0
            # (two lines). IPLD prefetches the next line on an I-cache
            # miss, in the same page; DPLD trains on D-cache misses,
            # sequential or strided. gem5 prefetchers do not cross a 4 KB
            # page without an MMU attached, as the C906 I-prefetch requires.
            icache.prefetcher = TaggedPrefetcher(degree=1, on_miss=True)
            dcache.prefetcher = StridePrefetcher(degree=2, on_miss=True)
        system.cpu.icache = icache
        system.cpu.dcache = dcache
        system.cpu.icache_port = icache.cpu_side
        # The hardware page-table walk reads the PTEs through the D-cache
        # (manual 5.2.2.2), so the walkers share the L1D with the data
        # side. Zero-latency crossbar: it adds no cycles to a data access.
        system.cpu.l1d_xbar = L2XBar(
            frontend_latency=0,
            forward_latency=0,
            response_latency=0,
            snoop_response_latency=0,
        )
        system.cpu.dcache_port = system.cpu.l1d_xbar.cpu_side_ports
        system.cpu.mmu.connectWalkerPorts(
            system.cpu.l1d_xbar.cpu_side_ports,
            system.cpu.l1d_xbar.cpu_side_ports,
        )
        system.cpu.l1d_xbar.mem_side_ports = dcache.cpu_side
        icache.mem_side = system.membus.cpu_side_ports
        dcache.mem_side = system.membus.cpu_side_ports
        system.cpu.connectUncachedPorts(
            system.membus.cpu_side_ports, system.membus.mem_side_ports
        )
    else:
        system.cpu.connectAllPorts(
            system.membus.cpu_side_ports,
            system.membus.cpu_side_ports,
            system.membus.mem_side_ports,
        )

    system.mem_ctrl = MemCtrl(dram=DDR3_1600_8x8(range=system.mem_ranges[0]))
    system.mem_ctrl.port = system.membus.mem_side_ports
    return system


def cache_of(system, level):
    """The L1 a fault target names ('l1d' or 'l1i'), or None."""
    return {
        "l1d": getattr(system.cpu, "dcache", None),
        "l1i": getattr(system.cpu, "icache", None),
    }.get(level.lower())


# ------------------------------------------------------------ ELF symbols


def elf_symbols(path):
    """{name: value} of an ELF64 little-endian file's .symtab."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        fail("d1_board: %s is not an ELF64 little-endian file" % path)
    shoff, = struct.unpack_from("<Q", data, 0x28)
    shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
    sections = [
        struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shentsize)
        for i in range(shnum)
    ]
    out = {}
    for sh in sections:
        if sh[1] != 2:  # SHT_SYMTAB
            continue
        strtab = sections[sh[6]]
        str_off = strtab[4]
        off, size, entsize = sh[4], sh[5], sh[9]
        for i in range(size // entsize):
            name_off, _info, _other, _shndx, value, _sz = struct.unpack_from(
                "<IBBHQQ", data, off + i * entsize
            )
            if not name_off:
                continue
            end = data.index(b"\0", str_off + name_off)
            out[data[str_off + name_off : end].decode()] = value
    return out


def symbol_addr(symbols, name, what):
    """A symbol's value, or a number given as is (0x... or decimal)."""
    try:
        return int(name, 0)
    except ValueError:
        pass
    if name not in symbols:
        fail("d1_board: %s symbol %r is not in the ELF" % (what, name))
    return symbols[name]


def parse_pokes(specs, symbols):
    """--poke VAR=VALUE@PC[:SIZE] -> FIMController poke vectors."""
    pcs, addrs, values, sizes = [], [], [], []
    for spec in specs or []:
        try:
            lhs, pc = spec.split("@", 1)
            var, value = lhs.split("=", 1)
            size = 4
            if ":" in pc:
                pc, size = pc.split(":", 1)
                size = int(size, 0)
        except ValueError:
            fail("d1_board: --poke %r is not VAR=VALUE@PC[:SIZE]" % spec)
        pcs.append(symbol_addr(symbols, pc, "poke PC"))
        addrs.append(symbol_addr(symbols, var, "poke variable"))
        values.append(int(value, 0))
        sizes.append(size)
    return pcs, addrs, values, sizes


# --------------------------------------------------------------- the run


def terminal_path():
    return os.path.join(m5.options.outdir, "system.platform.terminal")


# Exit causes run() returns, as fim_golden_d1.py / fim_inject_d1.py print
# them (FIM_EXIT_CAUSE). hfim-core reads "fim_exit" as a run that reached
# the end of the window and "max_insts" as a hang (hang_icount_factor).
def fail(message):
    """End the script with exit status 1 after printing message.
    gem5 casts the code of a SystemExit to an int in C++: SystemExit with a
    string aborts gem5 (pybind11 cast_error) and the message is lost."""
    sys.stdout.flush()
    sys.stderr.write(message + "\n")
    sys.stderr.flush()
    raise SystemExit(1)


CAUSE_FIM_EXIT = "fim_exit"
CAUSE_HANG = "max_insts"
CAUSE_MAX_TICKS = "max_ticks"
CAUSE_UART_LINES = "uart_lines"
# A single-run image stopped at the UART line limit before fim_exit: a run
# limit, as max_insts and max_ticks are (fim_golden_d1 and fim_inject_d1
# refuse the two stops together; this names the end if it happens anyway).
CAUSE_MAX_UART_LINES = "max_uart_lines"
MAX_INSTS_CAUSE = "a thread reached the max instruction count"


def report_exit(cause, total_insts):
    """Print how the run ended, for hfim-core (FIM_EXIT_CAUSE), and flush
    it. gem5's stdout is a file, so it is block buffered: without the
    flush, a teardown that fails after the run (gem5 v23's Py_FinalizeEx)
    loses the record and the run is left without its cause."""
    print("Exiting @ tick %d because %s" % (m5.curTick(), cause))
    print("FIM_EXIT_CAUSE: %s" % cause)
    print("FIM_TOTAL_INSTRUCTIONS: %d" % total_insts)
    sys.stdout.flush()


def single_run_cause(cause):
    """The exit cause a --stop-at-fim-exit run prints. It ends at fim_exit
    or at a limit (a hang: max_insts, max_ticks, max_uart_lines); anything
    else ended it without reaching fim_exit, and is printed as an abort,
    which hfim-core counts as a crash, so the run is never compared with
    the golden."""
    if cause in (CAUSE_FIM_EXIT, CAUSE_HANG, CAUSE_MAX_TICKS):
        return cause
    if cause == CAUSE_UART_LINES:
        return CAUSE_MAX_UART_LINES
    return "abort (%s)" % cause


def run(stop_after_lines=0, max_ticks=0, chunk_ticks=0, progress=None):
    """Simulate until a non-limit exit, N UART lines, or max_ticks.
    Returns (cause, uart_bytes); with stop_after_lines, the bytes are cut
    after the Nth line, so two runs that print the same lines compare
    equal wherever inside a step the last one landed. The UART is checked
    every 0.25 ms of simulated time when counting lines, every 20 ms
    otherwise.

    progress: a function returning the committed instruction count. With
    it the run is checked every 1 ms of simulated time and ends as a hang
    (CAUSE_HANG) when a whole check commits nothing: a trap with no
    handler (these images set no mtvec) fetches from an address nothing
    answers, faults again, and never commits, so the instruction limit
    alone would never end it. 1 ms is a million cycles at 1 GHz.
    The first commit of the exit PC (FIMController exit_at_pc) ends the
    run as CAUSE_FIM_EXIT; reaching --max-insts ends it as CAUSE_HANG."""
    if not chunk_ticks:
        if progress is not None:
            chunk_ticks = int(1e9)
        else:
            chunk_ticks = int(0.25e9) if stop_after_lines else int(20e9)
    term = terminal_path()
    last = progress() if progress is not None else 0
    while True:
        step = chunk_ticks
        if max_ticks:
            left = max_ticks - m5.curTick()
            if left <= 0:
                cause = CAUSE_MAX_TICKS
                break
            step = min(step, left)
        ev = m5.simulate(step)
        if ev.getCause() != "simulate() limit reached":
            cause = ev.getCause()
            if cause == "fim_exit_at_pc":
                cause = CAUSE_FIM_EXIT
            elif cause == MAX_INSTS_CAUSE:
                cause = CAUSE_HANG
            break
        if progress is not None:
            now = progress()
            if now == last:
                print("d1_board: no instruction committed in %d ticks at "
                      "tick %d; the run is a hang" % (step, m5.curTick()))
                cause = CAUSE_HANG
                break
            last = now
        if stop_after_lines:
            text = open(term, "rb").read() if os.path.exists(term) else b""
            if text.count(b"\n") >= stop_after_lines:
                cause = CAUSE_UART_LINES
                break
    text = open(term, "rb").read() if os.path.exists(term) else b""
    if stop_after_lines:
        lines = text.split(b"\n")
        if len(lines) > stop_after_lines:
            text = b"\n".join(lines[:stop_after_lines]) + b"\n"
    return cause, text


def drop_columns(text, columns):
    """The UART text with the given 0-based tab-separated columns removed
    from every line that has them (e.g. a cycles column that changes from
    run to run while the result does not)."""
    if not columns:
        return text
    out = []
    for line in text.decode("utf-8", "replace").split("\n"):
        fields = line.split("\t")
        if len(fields) > max(columns):
            fields = [f for i, f in enumerate(fields) if i not in columns]
        out.append("\t".join(fields))
    return "\n".join(out).encode()
