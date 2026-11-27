# gem5 full-system config: an Allwinner D1 (XuanTie C906) board running a
# bare-metal image as the board loads it, unchanged.
#
#   gem5.opt d1_baremetal.py --elf IMAGE.elf [--cpu minor] [--caches]
#            [--lines N] [--max-seconds S]
#
# Memory map (D1 user manual, memory mapping chapter; what the images use):
#   0x02000000  GPIO            register file
#   0x02001000  CCU             register file, PLL lock bit (28) always set
#   0x02050000  timer/watchdog  register file (software_reset writes it)
#   0x02500000  UART0           16550 at a 4-byte stride -> terminal
#   0x10000000  PLIC (64 MB)    register file (no device interrupt is used)
#   0x14000000  CLINT           gem5 Clint, mtime from a 24 MHz RTC
#   0x40000000  DDR3            1 GB
#
# The run stops after --lines UART lines (a line is one '\n') or after
# --max-seconds of simulated time. UART output is in <outdir>/uart.txt and,
# as gem5 writes it, in <outdir>/system.platform.terminal.

import argparse
import os

import m5
from m5.objects import *

parser = argparse.ArgumentParser()
parser.add_argument("--elf", required=True, help="bare-metal image (ELF)")
parser.add_argument(
    "--cpu", choices=["atomic", "timing", "minor", "o3"], default="atomic"
)
parser.add_argument("--cpu-clock", default="1GHz")
parser.add_argument("--caches", action="store_true", help="L1I and L1D")
parser.add_argument("--l1i-size", default="32kB")
parser.add_argument("--l1i-assoc", type=int, default=2)
parser.add_argument("--l1d-size", default="32kB")
parser.add_argument("--l1d-assoc", type=int, default=4)
parser.add_argument("--cacheline-size", type=int, default=64)
parser.add_argument(
    "--no-prefetch", dest="prefetch", action="store_false",
    help="leave out the mhint I/D prefetchers",
)
parser.add_argument("--tlb-entries", type=int, default=128)
parser.add_argument("--fim-report", default="", help="FIMController report")
parser.add_argument("--fim-cache", choices=["l1d", "l1i"], default="l1d")
parser.add_argument("--fim-cache-addr", type=lambda x: int(x, 0), default=0)
parser.add_argument("--fim-byte", type=int, default=-1)
parser.add_argument("--fim-mask", type=lambda x: int(x, 0), default=1)
parser.add_argument("--fim-at-inst", type=int, default=0)
parser.add_argument("--fim-probe-pc", type=lambda x: int(x, 0), default=0)
parser.add_argument("--mem-size", default="1GB")
parser.add_argument("--rtc-frequency", default="24MHz")
parser.add_argument("--lines", type=int, default=0, help="stop after N lines")
parser.add_argument("--max-seconds", type=float, default=0.0)
parser.add_argument(
    "--chunk-ms", type=float, default=50.0, help="UART check interval"
)
args = parser.parse_args()

CPU = {
    "atomic": RiscvAtomicSimpleCPU,
    "timing": RiscvTimingSimpleCPU,
    "minor": RiscvMinorCPU,
    "o3": RiscvO3CPU,
}[args.cpu]

system = System()
system.clk_domain = SrcClockDomain(
    clock="100MHz", voltage_domain=VoltageDomain()
)
system.cpu_clk_domain = SrcClockDomain(
    clock=args.cpu_clock, voltage_domain=VoltageDomain()
)
system.mem_mode = "atomic" if args.cpu == "atomic" else "timing"
system.cache_line_size = args.cacheline_size
system.mem_ranges = [AddrRange(start=0x40000000, size=args.mem_size)]

system.workload = RiscvBareMetal(bootloader=args.elf)

system.membus = SystemXBar()
# An address nothing claims gets an error response instead of a gem5
# fatal: a real access then takes an access fault, and a wrong-path load
# (MinorCPU issues them, e.g. a load through a register just restored to
# 0) is squashed with its error.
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
# (C906 manual 5.2.2). gem5 has one fully associative TLB per side; each
# gets the jTLB's 128 entries.
system.cpu.mmu.itb.size = args.tlb_entries
system.cpu.mmu.dtb.size = args.tlb_entries

if args.caches:
    # The C906 L1 (C906 R1S0 user manual, ch. 7; sizes from the D1 user
    # manual 2.2.1, 32 KB + 32 KB): I-cache 2-way, D-cache 4-way, 64-byte
    # lines, FIFO replacement, both VIPT (gem5 indexes physically; with
    # 4 KB pages and 8 KB per way the index uses one VA bit, identical to
    # the PA bit under the images' identity mapping). The D-cache is
    # write-back: MHCR.WB is wired to 1 (manual 16.1.7.2; openc906
    # aq_cp0_ext_csr.v `assign wb = 1'b1;`), and mhcr = 0x77 sets
    # write-allocate, which is gem5's classic cache.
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
        # mhint = 0x104: IPLD (bit 8) and DPLD (bit 2) on, D_DIS = 0 (two
        # lines). IPLD prefetches the next line on an I-cache miss, in
        # the same page; DPLD trains on D-cache misses, sequential or
        # strided. gem5 prefetchers do not cross a 4 KB page without an
        # MMU attached, as the C906 I-prefetch requires.
        icache.prefetcher = TaggedPrefetcher(degree=1, on_miss=True)
        dcache.prefetcher = StridePrefetcher(degree=2, on_miss=True)
    system.cpu.icache = icache
    system.cpu.dcache = dcache
    system.cpu.icache_port = icache.cpu_side
    # The hardware page-table walk reads the PTEs through the D-cache
    # (manual 5.2.2.2), so the walkers share the L1D with the data side.
    # Zero-latency crossbar: it adds no cycles to a data access.
    system.cpu.l1d_xbar = L2XBar(
        frontend_latency=0,
        forward_latency=0,
        response_latency=0,
        snoop_response_latency=0,
    )
    system.cpu.dcache_port = system.cpu.l1d_xbar.cpu_side_ports
    system.cpu.mmu.connectWalkerPorts(
        system.cpu.l1d_xbar.cpu_side_ports, system.cpu.l1d_xbar.cpu_side_ports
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

# Fault injection (FIMController): one cache fault at a committed
# instruction count. --fim-probe-pc records the count at which a PC first
# commits (fim_init_icount in the report), to find that count.
if args.fim_report:
    inject = args.fim_at_inst > 0
    fim = FIMController(
        cpu=system.cpu,
        manager=system.cpu,
        enabled=inject,
        fault_type="cache",
        fault_model="bit_flip",
        fault_mask=args.fim_mask,
        inject_at_instruction=args.fim_at_inst,
        fim_init_addr=args.fim_probe_pc,
        output_file=args.fim_report,
        state_dump_file=args.fim_report + ".state",
        dump_registers=False,
    )
    fim.target_cache = (
        system.cpu.dcache if args.fim_cache == "l1d" else system.cpu.icache
    )
    fim.cache_addr = args.fim_cache_addr
    fim.cache_byte = args.fim_byte
    system.fault_injector = fim

system.mem_ctrl = MemCtrl(dram=DDR3_1600_8x8(range=system.mem_ranges[0]))
system.mem_ctrl.port = system.membus.mem_side_ports

root = Root(full_system=True, system=system)
m5.disableAllListeners()
m5.instantiate()

term = os.path.join(m5.options.outdir, "system.platform.terminal")
chunk = int(args.chunk_ms * 1e9)  # ticks are ps
limit = int(args.max_seconds * 1e12) if args.max_seconds else 0
cause = "limit"
while True:
    ev = m5.simulate(chunk)
    if ev.getCause() != "simulate() limit reached":
        cause = ev.getCause()
        break
    text = open(term, "rb").read() if os.path.exists(term) else b""
    if args.lines and text.count(b"\n") >= args.lines:
        cause = "lines"
        break
    if limit and m5.curTick() >= limit:
        break
text = open(term, "rb").read() if os.path.exists(term) else b""
open(os.path.join(m5.options.outdir, "uart.txt"), "wb").write(text)
print(
    "d1_baremetal: stop=%s tick=%d lines=%d"
    % (cause, m5.curTick(), text.count(b"\n"))
)
