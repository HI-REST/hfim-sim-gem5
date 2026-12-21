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
#
# The machine has three independent parts, each off unless asked for:
#
#   core    --cpu-type C906MinorCPU: MinorCPU with the C906 pipeline,
#           decoder and L1 timing. MinorCPU, its aliases and no
#           --cpu-type keep gem5's generic MinorCPU, as 23.5.0 built it.
#   port    --axi-divider N: the C906's 128-bit AXI port between the L1s
#           and the memory bus, at the CPU clock / N.
#   memory  --dram-bus-clock, --dram-ranks, --dram-device-width and
#           --dram-tck, all four: a DDR3 channel on the D1's 16-bit
#           DRAM interface. Without them the memory is gem5's
#           DDR3_1600_8x8 in the system clock domain, as in 23.5.0.
#
# --cpu-clock is the clock of every CPU, 1GHz unless given. The values
# the Nezha calibration used (NEZHA_CALIBRATION) are never filled in: a
# C906MinorCPU run prints whether it is that machine, and if not, each
# setting that differs.

import decimal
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
    # The only name that selects the C906 core timing.
    "c906minorcpu": "RiscvMinorCPU",
}
C906_CPU = "C906MinorCPU"

# Fixed by the D1 and its core, whatever the board. aq_biu_top.v has 128
# data bits. The D1 DRAM controller has a 16-bit DDR3 interface (D1 user
# manual, DRAM chapter), so a rank is one x16 device or two x8 devices.
AXI_PORT_BYTES = 16
DRAM_CHANNEL_BITS = 16
# What a board chooses, and the values this builder accepts. The CCU's
# RISC-V AXI divider is a 2-bit N+1 field. tCK spans DDR3-2133 to DDR3-800.
AXI_DIVIDERS = (1, 2, 3, 4)
DRAM_RANKS = (1, 2)
DRAM_DEVICE_WIDTHS = (8, 16)
DRAM_TCK_PS = (937, 2500)
DRAM_OPTIONS = (
    "--dram-bus-clock", "--dram-ranks", "--dram-device-width", "--dram-tck",
)
# DDR3_1600_8x8's counts of tCK, kept at any tCK: an 8-beat burst takes 4
# clocks, CL = tRCD = tRP = 11, read-to-write and rank switch take 2. Its
# other timings (tRAS, tWR, tRTP, tRRD, tXAW, tRFC, tREFI, tWTR, ...)
# keep their nanoseconds, and its 8 banks and 512 MiB device size stay.
DDR3_TCK_COUNTS = (
    ("tBURST", 4), ("tCL", 11), ("tRCD", 11), ("tRP", 11),
    ("tRTW", 2), ("tCS", 2),
)

# The machine the D1.1 study compared with the Nezha board, with
# C906MinorCPU. Used only to say whether a run is that machine.
NEZHA_CALIBRATION = (
    ("--cpu-clock", "1008MHz"),       # 24 MHz x 42 (boot firmware)
    ("--l1i-size", "32kB"),
    ("--l1i-assoc", 2),
    ("--l1d-size", "32kB"),
    ("--l1d-assoc", 4),
    ("--cacheline-size", 64),
    ("--tlb-entries", 128),
    ("--rtc-frequency", "24MHz"),
    ("--axi-divider", 2),             # firmware: AXI at CPU / 2
    ("--dram-bus-clock", "396MHz"),   # PLL_DDR 1584 MHz / 4
    ("--dram-ranks", 2),
    ("--dram-device-width", 16),
    ("--dram-tck", "1263ps"),         # 792 MHz DDR clock
)


def add_board_args(parser):
    """Board options. The cache ones keep the names fim_system.py uses, so
    hfim's cache_config arguments reach this board unchanged."""
    parser.add_argument(
        "--cpu-type", default="MinorCPU",
        help="AtomicSimpleCPU, TimingSimpleCPU, MinorCPU, O3CPU, or "
        "C906MinorCPU for the C906 core timing",
    )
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
    parser.add_argument(
        "--axi-divider", type=int, default=None,
        help="put the C906's 128-bit AXI port between the L1s and the "
        "memory bus, clocked at CPU clock / N (1 to 4; the Nezha "
        "firmware uses 2); without it the L1s use the memory bus",
    )
    parser.add_argument(
        "--dram-bus-clock", default=None,
        help="clock of the memory bus and DRAM controller (Nezha: 396MHz)",
    )
    parser.add_argument(
        "--dram-ranks", type=int, default=None,
        help="DDR3 ranks on the D1's 16-bit channel (1 or 2; Nezha: 2)",
    )
    parser.add_argument(
        "--dram-device-width", type=int, default=None,
        help="data bits of one DDR3 device (8 or 16; Nezha: 16)",
    )
    parser.add_argument(
        "--dram-tck", default=None,
        help="DDR3 clock period, 937ps to 2500ps, or the DDR clock "
        "(Nezha: 1263ps); give all four --dram-* options or none",
    )
    return parser


def _cpu_key(name):
    key = name.lower()
    if key not in CPU_TYPES:
        fail("d1_board: --cpu-type=%s is not one of %s (any case)" % (
            name, ", ".join(sorted(CPU_TYPES))))
    return key


def cpu_class(name):
    return getattr(m5.objects, CPU_TYPES[_cpu_key(name)])


def is_c906(name):
    """True for the C906 core timing (C906MinorCPU, in any case)."""
    return _cpu_key(name) == C906_CPU.lower()


# ------------------------------------------------- board options, checked


def _ticks(seconds):
    """gem5 ticks (1 ps) of a time, rounded as gem5's ticks.fromSeconds."""
    return int(decimal.Decimal(seconds * 1e12).to_integral_value(
        decimal.ROUND_HALF_UP))


def _period_ticks(option, value):
    """The period, in ticks, of a clock given as a frequency, a period or
    a tick count (992t), read as gem5 reads a Clock parameter. fail() for
    anything else."""
    from m5.util.convert import anyToLatency

    text = str(value)
    try:
        if text.endswith("t"):
            ticks = int(text[:-1])
        else:
            seconds = anyToLatency(text)
            ticks = _ticks(seconds) if seconds > 0 else 0
    except (TypeError, ValueError, OverflowError):
        ticks = 0
    # A gem5 clock period must fit in an unsigned 64-bit Tick.
    if not 0 < ticks < 2**64:
        fail("d1_board: %s=%s is not a clock: give a frequency (396MHz) "
             "or a period (1263ps)" % (option, value))
    return ticks


def _size_bytes(option, value):
    from m5.util.convert import toMemorySize

    try:
        return toMemorySize(str(value))
    except (TypeError, ValueError):
        fail("d1_board: %s=%s is not a size (32kB)" % (option, value))


class DramChannel:
    """A DDR3 channel on the D1's 16-bit DRAM interface."""

    def __init__(self, bus_clock, ranks, device_width, tck_ps):
        self.bus_clock = bus_clock
        self.ranks = ranks
        self.device_width = device_width
        self.tck_ps = tck_ps
        self.devices_per_rank = DRAM_CHANNEL_BITS // device_width
        # DDR3 page size: 1 KiB for a x8 device, 2 KiB for a x16 device.
        self.rowbuffer = "2KiB" if device_width == 16 else "1KiB"

    def timings(self):
        """(parameter, value) of tCK and what is counted in tCK."""
        out = [("tCK", "%dps" % self.tck_ps)]
        out += [(name, "%dps" % (count * self.tck_ps))
                for name, count in DDR3_TCK_COUNTS]
        return out

    def describe(self):
        return "DDR3 with a %s bus, %d rank%s of %d x%d device%s, tCK %dps" % (
            self.bus_clock, self.ranks, "s" if self.ranks > 1 else "",
            self.devices_per_rank, self.device_width,
            "s" if self.devices_per_rank > 1 else "", self.tck_ps)


def _dram_channel(args):
    """The DRAM options as a DramChannel, None when none is given."""
    given = [getattr(args, "dram_bus_clock", None),
             getattr(args, "dram_ranks", None),
             getattr(args, "dram_device_width", None),
             getattr(args, "dram_tck", None)]
    if all(value is None for value in given):
        return None
    missing = [o for o, v in zip(DRAM_OPTIONS, given) if v is None]
    if missing:
        fail("d1_board: %s missing: the four %s options describe one DDR3 "
             "channel, so give all four or none (none keeps gem5's "
             "DDR3_1600_8x8). The Nezha calibration used "
             "--dram-bus-clock=396MHz --dram-ranks=2 "
             "--dram-device-width=16 --dram-tck=1263ps"
             % (" ".join(missing), " ".join(DRAM_OPTIONS)))
    bus_clock, ranks, width, tck = given
    if ranks not in DRAM_RANKS:
        fail("d1_board: --dram-ranks=%s: the D1 takes %s"
             % (ranks, " or ".join(map(str, DRAM_RANKS))))
    if width not in DRAM_DEVICE_WIDTHS:
        fail("d1_board: --dram-device-width=%s: a device on the D1's %d-bit "
             "channel is x%s" % (width, DRAM_CHANNEL_BITS,
                                 " or x".join(map(str, DRAM_DEVICE_WIDTHS))))
    tck_ps = _period_ticks("--dram-tck", tck)
    low, high = DRAM_TCK_PS
    if not low <= tck_ps <= high:
        fail("d1_board: --dram-tck=%s is %dps: DDR3 runs at %dps to %dps"
             % (tck, tck_ps, low, high))
    if _period_ticks("--dram-bus-clock", bus_clock) < tck_ps:
        fail("d1_board: --dram-bus-clock=%s is faster than the DDR clock "
             "(--dram-tck=%s); the controller runs at the DDR clock or "
             "slower (the Nezha: half of it)" % (bus_clock, tck))
    return DramChannel(bus_clock, ranks, width, tck_ps)


class BoardProfile:
    """What build_d1_system builds from its options: the CPU, whether it
    has the C906 core timing, the AXI divider (None: no AXI port), the
    DRAM channel (None: gem5's DDR3_1600_8x8), whether the L1D gets the
    C906 line-fill interlock, and, for the C906 core, every setting that
    differs from the Nezha calibration as (option, given, calibrated)."""

    def __init__(self, cpu_type, c906, axi_divider, dram, c906_lfb, gaps):
        self.cpu_type = cpu_type
        self.c906 = c906
        self.axi_divider = axi_divider
        self.dram = dram
        self.c906_lfb = c906_lfb
        self.gaps = gaps

    @property
    def calibrated(self):
        """The machine the Nezha calibration measured, and only it."""
        return self.c906 and not self.gaps

    def describe(self):
        """The line a run prints about its machine, or None for a machine
        23.5.0 also built (no C906 core, no port, no DRAM options)."""
        parts = []
        if self.axi_divider:
            parts.append("AXI port at CPU clock / %d" % self.axi_divider)
        if self.dram:
            parts.append(self.dram.describe())
        if not self.c906:
            if not parts:
                return None
            return "d1_board: %s with gem5's generic timing; %s" % (
                self.cpu_type, "; ".join(parts))
        if self.calibrated:
            return ("d1_board: %s, the calibrated Nezha D1 machine "
                    "(C906 core and L1 timing at %s; %s)"
                    % (C906_CPU, dict(NEZHA_CALIBRATION)["--cpu-clock"],
                       "; ".join(parts)))
        gaps = ["%s %s (calibrated: %s)" % gap for gap in self.gaps]
        return ("d1_board: %s, C906 core and L1 timing, NOT the calibrated "
                "Nezha D1 machine: %s" % (C906_CPU, "; ".join(gaps)))


def _calibration_gaps(args, axi_divider, dram, c906_lfb):
    """(option, given, calibrated) for each setting of a C906MinorCPU run
    that differs from NEZHA_CALIBRATION. Values compare as gem5 reads
    them: 1.008GHz is 1008MHz, 32768B is 32kB."""
    calibrated = dict(NEZHA_CALIBRATION)
    gaps = []

    def differ(option, given, same, shown=None):
        if not same:
            gaps.append((option, given if shown is None else shown,
                         calibrated[option]))

    def clock(option, given):
        differ(option, given, _period_ticks(option, given)
               == _period_ticks(option, calibrated[option]))

    clock("--cpu-clock", args.cpu_clock)
    if not args.caches:
        gaps.append(("--no-caches", "given", "both L1 caches"))
    else:
        for option in ("--l1i-size", "--l1d-size"):
            given = getattr(args, option[2:].replace("-", "_"))
            differ(option, given, _size_bytes(option, given)
                   == _size_bytes(option, calibrated[option]))
        for option in ("--l1i-assoc", "--l1d-assoc", "--cacheline-size"):
            given = getattr(args, option[2:].replace("-", "_"))
            differ(option, given, given == calibrated[option])
        if not args.prefetch:
            gaps.append(("--no-prefetch", "given", "both prefetchers"))
        if not c906_lfb:
            gaps.append(("C906 L1D line-fill interlock", "off for this "
                         "L1D geometry", "on at 32kB, 4-way, 64-byte lines"))
    differ("--tlb-entries", args.tlb_entries,
           args.tlb_entries == calibrated["--tlb-entries"])
    # The RTC takes a Frequency, unlike the CPU and memory Clock fields.
    from m5.util.convert import toFrequency
    try:
        rtc = toFrequency(str(args.rtc_frequency))
    except (TypeError, ValueError):
        fail("d1_board: --rtc-frequency=%s is not a frequency"
             % args.rtc_frequency)
    _period_ticks("--rtc-frequency", args.rtc_frequency)
    differ("--rtc-frequency", args.rtc_frequency,
           rtc == toFrequency(calibrated["--rtc-frequency"]))
    differ("--axi-divider", axi_divider,
           axi_divider == calibrated["--axi-divider"],
           shown=axi_divider or "not given (no AXI port)")
    if dram is None:
        gaps.append(("--dram-*", "not given (gem5's DDR3_1600_8x8)",
                     " ".join("%s=%s" % (o, calibrated[o])
                              for o in DRAM_OPTIONS)))
    else:
        clock("--dram-bus-clock", dram.bus_clock)
        differ("--dram-ranks", dram.ranks,
               dram.ranks == calibrated["--dram-ranks"])
        differ("--dram-device-width", dram.device_width,
               dram.device_width == calibrated["--dram-device-width"])
        differ("--dram-tck", "%dps" % dram.tck_ps, dram.tck_ps
               == _period_ticks("--dram-tck", calibrated["--dram-tck"]))
    return gaps


def board_profile(args):
    """Check the board options and return the BoardProfile they select.
    Reads args only, so an invalid or incompatible option stops the
    script (fail()) before any SimObject exists."""
    c906 = is_c906(args.cpu_type)
    _period_ticks("--cpu-clock", args.cpu_clock)
    axi_divider = getattr(args, "axi_divider", None)
    if axi_divider is not None:
        if axi_divider not in AXI_DIVIDERS:
            fail("d1_board: --axi-divider=%s: the D1 divides the CPU clock "
                 "by %s" % (axi_divider, ", ".join(map(str, AXI_DIVIDERS))))
        if not args.caches:
            fail("d1_board: --axi-divider needs the L1 caches: the AXI "
                 "port connects them to the memory bus (drop --no-caches "
                 "or --axi-divider)")
    dram = _dram_channel(args)
    c906_lfb = c906 and args.caches and (
        _size_bytes("--l1d-size", args.l1d_size) == 32768
        and args.l1d_assoc == 4 and args.cacheline_size == 64)
    gaps = _calibration_gaps(args, axi_divider, dram, c906_lfb) if c906 \
        else []
    name = C906_CPU if c906 else args.cpu_type
    return BoardProfile(name, c906, axi_divider, dram, c906_lfb, gaps)


def _c906_pipeline(cpu):
    """One instruction per stage, including the retirement boundary."""
    from m5.objects.BaseMinorCPU import (
        MinorDefaultIntFU, MinorDefaultIntMulFU, MinorDefaultMemFU,
    )
    from m5.objects.RiscvCPU import C906MulDelay

    # OpenC906 manual 2.2.2 and 2.2.3. Fetch1 transports an aligned
    # 32-bit word (aq_ifu_icache.v). The six halfwords in aq_ifu_ibuf.v
    # can hold three such words. Fetch2 and Decode each pass one inst.
    cpu.fetch1LineSnapWidth = 4
    cpu.fetch1LineWidth = 4
    cpu.fetch1FetchLimit = 2
    cpu.fetch2InputBufferSize = 3
    cpu.fetch1C906BTB = True
    cpu.fetch1RaiseAccessFault = True
    cpu.decodeInputWidth = 1
    cpu.decodeInputBufferSize = 1
    cpu.executeInputBufferSize = 1
    cpu.executeInputWidth = 1
    cpu.executeIssueLimit = 1
    cpu.executeCommitLimit = 1
    cpu.executeStrictCommit = True
    # Even identity-mapped data accesses consult the C906 micro-TLB
    # for page attributes (aq_mmu_utlb and PTW_MACH_PMP).
    cpu.mmu.dtb.c906_bare_dtlb = True
    cpu.fetch1ToFetch2BackwardDelay = 0
    # One dispatch stage. Feed a resolved EX1 redirect to the front end
    # on this edge so the next fetch uses the new PC. Split instructions
    # still have to fetch the second word (aq_ifu_pcgen, aq_ifu_ibuf).
    cpu.executeBranchDelay = 0
    cpu.fetch2ToDecodeForwardDelay = 0
    # EX1 address generation and EX2 load forwarding. A conditional
    # branch can use the dedicated LSU path in aq_iu_bju.
    cpu.executeForwardToAG = True
    # RVC has halfword targets. BiMode is an approximation to the C906
    # history table. Its BTB is direct mapped, unlike aq_ifu_btb.v.
    cpu.branchPred = BiModeBP(instShiftAmt=1, RASSize=4)
    cpu.executeLSQStoreBufferSize = 4  # aq_lsu_stb.v
    cpu.executeLSQMaxStoreBufferStoresPerCycle = 1
    cpu.executeLSQRequestsQueueSize = 4
    cpu.executeLSQPreserveErrors = True
    cpu.executeStopOnUnmodeledMemoryResponse = True
    # A data read that fails gives all ones and traps late, a buffered
    # store that fails is dropped (aq_lsu_lfb, aq_lsu_dc, aq_rtu_retire,
    # aq_biu_write_channel). What is left stops the run as above.
    cpu.executeC906BusError = True
    # Eight independent line fills in aq_lsu_lfb. Keep the four-entry
    # request queue and store buffer separate from outstanding transfers.
    cpu.executeLSQTransfersQueueSize = 8
    cpu.executeMaxAccessesInMemory = 8

    # Integer completion in EX1, data forwarded in EX2, multiply in EX3
    # (aq_iu_alu.v, aq_lsu_dc.v, aq_iu_mul.v). A narrow product can
    # retire in EX1. A wide product first iterates in the multiplier.
    for unit in cpu.executeFuncUnits.funcUnits:
        if isinstance(unit, MinorDefaultIntFU):
            unit.opLat = 1
            unit.timings[0].srcRegsRelativeLats = [0]
        elif isinstance(unit, MinorDefaultIntMulFU):
            unit.opLat = 1
            unit.timings[0].postCommitLat = 2
            unit.timings[0].extraCommitLatExpr = C906MulDelay()
        elif isinstance(unit, MinorDefaultMemFU):
            unit.timings[0].extraAssumedLat = 1
            unit.timings[0].srcRegsRelativeLats = [0]


def _c906_l1(system, icache, dcache, lfb):
    """The C906 L1 hit and miss paths, whatever the memory side is."""
    icache.mshrs = 2
    icache.write_buffers = 4
    # Only a fetch stage that handles the error can consume this reply.
    if getattr(system.cpu, "fetch1RaiseAccessFault", False):
        icache.retire_empty_ifetch_invalidation = True
    if getattr(system.cpu, "executeStopOnUnmodeledMemoryResponse", False):
        icache.stop_on_unmodeled_response = True
        dcache.stop_on_unmodeled_response = True
    # The six-bit physical interlock in aq_lsu_lfb_entry is specific to
    # 32kB, 4-way and 64-byte lines. Other geometries keep generic miss
    # handling (BoardProfile.c906_lfb).
    dcache.c906_lfb = lfb
    dcache.mshrs = 8  # line fill buffer depth in aq_lsu_lfb.v

    # aq_lsu_arb shares L1D with the page walker (aq_lsu_mcic). Start
    # local response occupancy at arrival. A queued L1D hit is already
    # one tick past the edge, so charging alignment twice creates a
    # spurious bubble between two consecutive scalar loads.
    system.cpu.l1d_xbar.header_latency = 0
    system.cpu.l1d_xbar.response_from_arrival = True
    dcache.tag_latency = 0
    dcache.data_latency = 0


def _axi_port(system, divider):
    """The core's 128-bit AXI port (aq_biu_top.v) at CPU clock / divider,
    between the L1s and the memory bus. L2XBar models the port only. No
    L2 cache is instantiated."""
    system.axi_clk_domain = DerivedClockDomain(
        clk_domain=system.cpu_clk_domain, clk_divider=divider
    )
    system.cpu_axi = L2XBar(
        width=AXI_PORT_BYTES, clk_domain=system.axi_clk_domain
    )
    system.cpu_axi.mem_side_ports = system.membus.cpu_side_ports
    # The downstream default responder advertises no address range.
    # Return the same bus error here for unmatched requests, including
    # speculative accesses which Minor can later squash.
    system.cpu_axi.badaddr_responder = BadAddr(warn_access="warn")
    system.cpu_axi.default = system.cpu_axi.badaddr_responder.pio
    return system.cpu_axi


def _dram(system, channel):
    """A DDR3 channel on the D1's 16-bit interface, independent of the
    mapped extent (--mem-size), from the --dram-* options."""
    # The D1 clocks the memory bus and the controller together, from
    # PLL_DDR (sun20i-d1 CCU). The Nezha firmware: PLL_DDR 1584 MHz, a
    # 792 MHz DDR clock and a 396 MHz bus.
    system.membus.clk_domain = SrcClockDomain(
        clock=channel.bus_clock, voltage_domain=VoltageDomain()
    )
    system.mem_ctrl.clk_domain = system.membus.clk_domain
    dram = system.mem_ctrl.dram
    dram.device_bus_width = channel.device_width
    dram.devices_per_rank = channel.devices_per_rank
    dram.device_rowbuffer_size = channel.rowbuffer
    dram.ranks_per_channel = channel.ranks
    for name, value in channel.timings():
        setattr(dram, name, value)


def build_d1_system(args, elf):
    """The board, its CPU, the L1s and the memory side the options
    select (board_profile, checked first). Returns the System."""
    if args.l2_size and not args.no_l2:
        fail(
            "d1_board: the D1 has no L2; drop l2_size from cache_config"
        )
    profile = board_profile(args)
    CPU = cpu_class(args.cpu_type)
    atomic = CPU is RiscvAtomicSimpleCPU
    c906 = profile.c906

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
    if c906:
        _c906_pipeline(system.cpu)
    system.cpu.createThreads()
    if c906:
        # aq_idu_id_split issues both halves of a paired access. The
        # per-decoder setting keeps other RISC-V platforms unchanged.
        for decoder in system.cpu.decoder:
            decoder.c906_split_pairs = True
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
            # MHINT 0x104 enables both prefetchers with D_DIS zero.
            # Keep the existing next-line and stride approximations.
            icache.prefetcher = TaggedPrefetcher(degree=1, on_miss=True)
            dcache.prefetcher = StridePrefetcher(degree=2, on_miss=True)
        system.cpu.icache = icache
        system.cpu.dcache = dcache
        system.cpu.icache_port = icache.cpu_side
        # The hardware page-table walk reads the PTEs through the D-cache
        # (manual 5.2.2.2), so the walkers share the L1D with the data
        # side. The crossbar enqueues the return even at zero delay.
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
        if c906:
            _c906_l1(system, icache, dcache, profile.c906_lfb)
        bus = system.membus
        if profile.axi_divider:
            bus = _axi_port(system, profile.axi_divider)
        icache.mem_side = bus.cpu_side_ports
        dcache.mem_side = bus.cpu_side_ports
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
    if profile.dram:
        _dram(system, profile.dram)
    system.mem_ctrl.port = system.membus.mem_side_ports

    line = profile.describe()
    if line:
        print(line)
        sys.stdout.flush()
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
UNMODELED_RESPONSE_EXIT_CODE = 86
UNMODELED_RESPONSE_CAUSES = frozenset((
    "FIM_SIMULATOR_STOP_V1 unmodeled_data_response",
    "FIM_SIMULATOR_STOP_V1 unmodeled_store_response",
    "FIM_SIMULATOR_STOP_V1 unmodeled_cache_response",
))


def is_unmodeled_memory_stop(cause):
    return cause in UNMODELED_RESPONSE_CAUSES


def report_exit(cause, total_insts):
    """Print how the run ended, for hfim-core (FIM_EXIT_CAUSE), and flush
    it. gem5's stdout is a file, so it is block buffered: without the
    flush, a teardown that fails after the run (gem5 v23's Py_FinalizeEx)
    loses the record and the run is left without its cause."""
    print("Exiting @ tick %d because %s" % (m5.curTick(), cause))
    print("FIM_EXIT_CAUSE: %s" % cause)
    print("FIM_TOTAL_INSTRUCTIONS: %d" % total_insts)
    sys.stdout.flush()


def finalize_run(cause):
    """Flush simulator artifacts before propagating a model stop."""
    m5.stats.dump()
    import _m5.core
    _m5.core.doExitCleanup()
    if is_unmodeled_memory_stop(cause):
        raise SystemExit(UNMODELED_RESPONSE_EXIT_CODE)


def drain_for_checkpoint():
    """Drain as m5.drain() does, and keep a model stop. m5.drain() simulates
    until "Finished drain" and discards every other exit event. A load or a
    buffered store whose error response arrives during the drain keeps its
    place in the LSQ, so that drain would never finish and the stop would
    never reach the wrapper. Returns the cause of the stop, or None once
    the system is drained (m5.checkpoint then finds nothing left to drain)."""
    import _m5.drain
    manager = _m5.drain.DrainManager.instance()
    while not manager.isDrained():
        if manager.tryDrain():
            break
        event = m5.simulate()
        while event.getCause() != "Finished drain":
            cause = event.getCause()
            if is_unmodeled_memory_stop(cause):
                if event.getCode() != UNMODELED_RESPONSE_EXIT_CODE:
                    raise RuntimeError("Invalid unmodeled memory stop code")
                return cause
            event = m5.simulate()
    return None


def single_run_cause(cause):
    """The exit cause a --stop-at-fim-exit run prints. It ends at fim_exit
    or at a limit (a hang: max_insts, max_ticks, max_uart_lines); anything
    else ended it without reaching fim_exit, and is printed as an abort,
    which hfim-core counts as a crash, so the run is never compared with
    the golden."""
    if (is_unmodeled_memory_stop(cause) or
            cause in (CAUSE_FIM_EXIT, CAUSE_HANG, CAUSE_MAX_TICKS)):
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
            if is_unmodeled_memory_stop(cause):
                if ev.getCode() != UNMODELED_RESPONSE_EXIT_CODE:
                    raise RuntimeError("Invalid unmodeled memory stop code")
            elif cause == "fim_exit_at_pc":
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
    if stop_after_lines and not is_unmodeled_memory_stop(cause):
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
