# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Verify the C906 profile in actual golden or injection config.ini files.

Run with one or more paths to m5out/config.ini from HFIM D1 runs. The
checks expect the calibrated Nezha machine: C906MinorCPU at 1008MHz,
both L1s at their default geometry with prefetching, 128-entry
instruction and data TLBs, a 24MHz RTC driving the CLINT,
--axi-divider=2 and the Nezha --dram-* options. Any other machine fails,
including plain MinorCPU. This checks the instantiated machine. Timing
accuracy needs board data.
"""

import argparse
import configparser
from pathlib import Path
import re

# d1_board.py NEZHA_CALIBRATION, as gem5 writes it to config.ini.
TLB_ENTRIES = 128
# --rtc-frequency=24MHz. gem5 writes a Frequency as its period in ticks.
RTC_PERIOD = 41667
# --dram-tck=1263ps and the cycle counts d1_board.py derives from it.
DRAM_TCK = 1263
DRAM_TCK_COUNTS = (("tBURST", 4), ("tCL", 11), ("tRCD", 11), ("tRP", 11),
                   ("tRTW", 2), ("tCS", 2))
_INT_PIN = re.compile(r"^(?P<owner>.+)\.int_pin(\[[0-9]+\])?$")


def check(path):
    ini = configparser.ConfigParser(interpolation=None)
    ini.optionxform = str
    with path.open() as stream:
        ini.read_file(stream)

    def verify(section, **values):
        for key, expected in values.items():
            value = ini.get(section, key, fallback=None)
            if value != str(expected):
                raise ValueError(
                    f"{path} [{section}] {key} expected {expected}, got {value}"
                )

    verify("system", cache_line_size=64, mem_mode="timing")
    verify("system.cpu_clk_domain", clock=992)
    verify("system.axi_clk_domain", clk_domain="system.cpu_clk_domain", clk_divider=2)
    verify("system.cpu_axi", clk_domain="system.axi_clk_domain", width=16,
           response_from_arrival="false")
    verify("system.membus", clk_domain="system.membus.clk_domain",
           response_from_arrival="false")
    verify("system.mem_ctrl", clk_domain="system.membus.clk_domain")
    verify("system.membus.clk_domain", clock=2525)
    verify("system.cpu.isa", type="RiscvISA", riscv_type="RV64")
    verify("system.cpu.decoder", type="RiscvDecoder", c906_split_pairs="true")
    verify(
        "system.cpu",
        type="BaseMinorCPU",
        enableIdling="true",
        clk_domain="system.cpu_clk_domain",
        fetch1LineSnapWidth=4,
        fetch1LineWidth=4,
        fetch1FetchLimit=2,
        fetch2InputBufferSize=3,
        fetch1C906BTB="true",
        fetch1ToFetch2BackwardDelay=0,
        executeBranchDelay=0,
        fetch2ToDecodeForwardDelay=0,
        executeForwardToAG="true",
        decodeInputWidth=1,
        decodeInputBufferSize=1,
        executeInputBufferSize=1,
        executeInputWidth=1,
        executeIssueLimit=1,
        executeCommitLimit=1,
        executeStrictCommit="true",
        executeMemoryIssueLimit=1,
        executeMemoryCommitLimit=1,
        executeAllowEarlyMemoryIssue="true",
        executeLSQRequestsQueueSize=4,
        executeLSQTransfersQueueSize=8,
        executeMaxAccessesInMemory=8,
        executeLSQStoreBufferSize=4,
        executeLSQMaxStoreBufferStoresPerCycle=1,
    )
    verify("system.cpu.mmu.dtb", type="RiscvTLB", entry_type="data",
           size=TLB_ENTRIES, c906_bare_dtlb="true")
    verify("system.cpu.mmu.itb", type="RiscvTLB", entry_type="instruction",
           size=TLB_ENTRIES, c906_bare_dtlb="false")
    verify(
        "system.cpu.branchPred",
        type="BiModeBP",
        RASSize=4,
        instShiftAmt=1,
        globalPredictorSize=8192,
    )
    for index in (0, 1, 2, 6):
        unit = f"system.cpu.executeFuncUnits.funcUnits{index}"
        verify(unit, opLat=1)
        verify(unit + ".timings", srcRegsRelativeLats=0,
               postCommitLat=2 if index == 2 else 0)
    verify("system.cpu.executeFuncUnits.funcUnits2.timings.extraCommitLatExpr",
           type="C906MulDelay")
    verify("system.cpu.executeFuncUnits.funcUnits6.timings", extraAssumedLat=1)
    verify(
        "system.cpu.l1d_xbar",
        header_latency=0,
        response_latency=0,
        response_from_arrival="true",
        cpu_side_ports=(
            "system.cpu.dcache_port system.cpu.mmu.itb.walker.port "
            "system.cpu.mmu.dtb.walker.port"
        ),
        mem_side_ports="system.cpu.dcache.cpu_side",
    )
    for side, ways, latency, mshrs, buffers in (
        ("icache", 2, 1, 2, 4),
        ("dcache", 4, 0, 8, 8),
    ):
        cache = "system.cpu." + side
        verify(
            cache,
            type="Cache",
            clk_domain="system.cpu_clk_domain",
            size=32768,
            assoc=ways,
            tag_latency=latency,
            data_latency=latency,
            response_latency=1,
            mshrs=mshrs,
            write_buffers=buffers,
            c906_lfb="true" if side == "dcache" else "false",
        )
        verify(cache + ".replacement_policy", type="FIFORP")
        if not ini.get(cache, "mem_side", fallback="").startswith(
                "system.cpu_axi.cpu_side_ports["):
            raise ValueError(f"{path} {cache} does not feed the CPU AXI port")
    verify("system.cpu.icache.prefetcher", type="TaggedPrefetcher",
           on_miss="true", degree=1)
    verify("system.cpu.dcache.prefetcher", type="StridePrefetcher",
           on_miss="true", degree=2)
    caches = {s for s in ini if ini.get(s, "type", fallback="") == "Cache"}
    if caches != {"system.cpu.icache", "system.cpu.dcache"}:
        raise ValueError(f"{path} unexpected cache hierarchy {sorted(caches)}")
    verify(
        "system.mem_ctrl.dram",
        clk_domain="system.membus.clk_domain",
        device_bus_width=16,
        device_rowbuffer_size=2048,
        devices_per_rank=1,
        ranks_per_channel=2,
        tCK=DRAM_TCK,
        **{name: count * DRAM_TCK for name, count in DRAM_TCK_COUNTS},
    )
    # mtime counts the pulses of the RTC wired to the CLINT, so the timer
    # runs at that RTC's rate, wherever the board puts either of them.
    clints = [s for s in ini if ini.get(s, "type", fallback="") == "Clint"]
    if not clints:
        raise ValueError(f"{path} has no Clint")
    for clint in clints:
        peer = _INT_PIN.match(ini.get(clint, "int_pin", fallback=""))
        if not peer:
            raise ValueError(f"{path} [{clint}] int_pin is not an RTC pin")
        verify(peer["owner"], type="RiscvRTC", frequency=RTC_PERIOD,
               int_pin=clint + ".int_pin")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("configs", nargs="+", type=Path)
    paths = parser.parse_args().configs
    for path in paths:
        check(path)
    print(f"Verified the C906 configuration in {len(paths)} simulator outputs")
