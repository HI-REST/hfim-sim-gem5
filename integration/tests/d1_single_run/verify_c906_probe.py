# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Check real OpenC906 and D1 Minor traces from timing/*.S."""

import argparse
import gzip
import json
import re
from collections import defaultdict
from pathlib import Path

from verify_c906_timing import check


# Offsets in the linked test payload, common to both reset addresses.
EXIT = {"scalar": 0x1A0, "fills": 0x1A8, "pending": 0x124,
        "fence": 0x158, "pages": 0x168, "dependencies": 0x208,
        "reservations": 0x15C, "writers": 0x1A8, "redirect_trap": 0x1BC,
        "illegal_trap": 0x1BC, "fp_disabled": 0x1BC,
        "fp_disabled_move": 0x1BC, "fp_enabled_move": 0x188,
        "overlap_fence": 0x13C,
        "load_pair": 0x128, "alias_pair": 0x12C,
        "pair_base": 0x154, "pair_lanes": 0x17C, "pair_repeat": 0x134}
PAIR_PCS = {
    "load_pair": [0x104],
    "alias_pair": [0x104],
    "pair_base": [0x110, 0x124, 0x138],
    "pair_lanes": [0x100, 0x114, 0x11C, 0x134, 0x13C, 0x148, 0x150, 0x15C],
    "pair_repeat": [0x100, 0x10C] * 12,
}
PART = re.compile(
    r"(\d+): system\.cpu: 0x([a-f0-9]+)\.\s*(\d+)\s+: th_\w+_(first|second) "
)
PERIOD = 992
BASE = 0x40000000
RETIRE = re.compile(r"(\d+): system\.cpu: 0x([a-f0-9]+)\s+:")
BRANCH = re.compile(
    r"(\d+): system\.cpu\.execute: (Predicted a branch|Unpredicted branch)"
    r" from 0x([a-f0-9]+) "
)
LOAD = re.compile(
    r"(\d+): system\.cpu\.dcache: access for ReadReq \[([a-f0-9]+):"
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def window(events, stop):
    start = next(i for i, (_, pc) in enumerate(events) if pc == 0x100)
    end = next(i for i, (_, pc) in enumerate(events) if pc == stop)
    require(start < end, "invalid start and stop PCs")
    return events[start:end+1]


def rtl_events(log, stop):
    edges = {}
    with log.open() as stream:
        for line in stream:
            if line.startswith("EDGE "):
                cols = line.split()[1:]
                require(len(cols) == 30, "unexpected signal count")
                tick = int(cols[0])
                require(tick not in edges, "duplicate edge")
                edges[tick] = cols
    require(list(edges) == list(range(min(edges), max(edges)+1)),
            "missing clock edge")
    trace = window([(t, int(v[2], 16)) for t, v in edges.items()
                    if v[1] == "1"], stop)
    redirects = set()
    for (tick, pc), (_, target) in zip(trace, trace[1:]):
        for cycle in (tick-1, tick):
            cols = edges[cycle]
            if (cols[9] == cols[11] == cols[12] == "1" and
                    int(cols[29], 16) == pc):
                require(int(cols[13], 16) == target, "incorrect RTL target")
                redirects.add(tick)
    return trace, redirects


def gem_events(log, stop):
    retired, redirects, reads = [], set(), []
    first_return = first_send = None
    with gzip.open(log, "rt") as stream:
        for line in stream:
            line = line.lstrip()
            if match := RETIRE.match(line):
                tick = int(match[1])
                require(tick % PERIOD == 0, "retirement off clock edge")
                retired.append((tick // PERIOD, int(match[2], 16) - BASE))
            if match := BRANCH.match(line):
                if ("none happened" in line or "wrong target" in line or
                        match[2] == "Unpredicted branch"):
                    redirects.add(int(match[1]) // PERIOD)
            if match := LOAD.match(line):
                reads.append((int(match[1]), int(match[2], 16) - BASE))
            if "system.cpu.dcache: sendMSHRQueuePacket:" in line:
                if first_send is None:
                    first_send = int(line.split(":")[0])
            if "system.cpu.dcache: recvTimingResp:" in line:
                if first_return is None:
                    first_return = int(line.split(":")[0])
    trace = window(retired, stop)
    require(all(b[0] > a[0] for a, b in zip(trace, trace[1:])),
            "more than one retirement per cycle")
    return trace, redirects, reads, first_return, first_send


def gaps(trace, redirects):
    values = defaultdict(list)
    warm = [i for i, (_, pc) in enumerate(trace) if pc == 0x100][1]
    for (tick, pc), (end, target) in zip(trace[warm:], trace[warm+1:]):
        values[pc, target, tick in redirects].append(end - tick - 1)
    return values


def rtl_loads(rtl):
    with (rtl / "wave.log").open() as stream:
        return [(int(cols[1]), int(cols[4], 16)) for line in stream
                if line.startswith("MEM ") and
                (cols := line.split())[2] == "1"]


def verify_pairs(kind, pcs, reads, rtl, log):
    # smart_run exposes both halves on its retirement port. Check each
    # half in gem5, then compare and count the architectural PC once.
    expected = PAIR_PCS[kind]
    with gzip.open(log, "rt") as stream:
        parts = [(int(m[1]), int(m[2], 16) - BASE, int(m[3]), m[4])
                 for line in stream if (m := PART.match(line.lstrip()))]
    require([(pc, index, name) for _, pc, index, name in parts] ==
            [(pc, index, name) for pc in expected
             for index, name in enumerate(("first", "second"))],
            "wrong split operation sequence")
    require(all(t % PERIOD == 0 for t, *_ in parts) and
            all(a[0] < b[0] for a, b in zip(parts, parts[1:])),
            "invalid split retirement edges")
    sites = set(expected)
    require([pc for pc in pcs if pc in sites] ==
            [pc for pc in expected for _ in range(2)],
            "unexpected RTL split count")
    for i, pc in enumerate(pcs):
        if pc in sites:
            require((pcs[i-1] == pc) != (pcs[i+1] == pc),
                    f"expected two consecutive operations at {pc:#x}")
    offsets = {
        "load_pair": [0, 0, 8],
        "alias_pair": [0, 0, 8, 64],
        "pair_base": [0, 72, 0, 8, 0, 72],
        "pair_lanes": [8, 12, 16, 20, 48, 56, 48, 56, 48, 56, 56, 64],
        "pair_repeat": [0, 8, 0, 8] * 12,
    }
    ref_reads = rtl_loads(rtl)
    require([a for _, a in reads] == [a for _, a in ref_reads] ==
            [0x40000 + offset for offset in offsets[kind]],
            "wrong addresses or demand read count")
    if kind == "pair_repeat":
        for name, accesses, period in (("gem5", reads, PERIOD),
                                       ("RTL", ref_reads, 1)):
            # Start after a full iteration so both accesses hit.
            for i in range(4, len(accesses), 2):
                require(accesses[i+1][0] - accesses[i][0] == period,
                        f"{name} split load spacing at read {i}")
    return [pc for i, pc in enumerate(pcs)
            if pc not in sites or pcs[i-1] != pc]


def verify(kind, m5out, rtl):
    check(m5out / "config.ini")
    state = json.loads((m5out / "state_dump.json").read_text())
    require(state["fim_exit_a0"] == 0, "guest check failed")
    require(not state["metadata"]["fault_injected"], "expected a golden")
    result = bytes(state["variables"]["result"]["data"])
    require(result == (12345).to_bytes(8, "little"), "wrong observable")
    require((rtl / "run_case.report").read_text().strip() == "TEST PASS",
            "OpenC906 check failed")
    require((rtl / "rtl.text").read_bytes()[0x100:] ==
            (rtl / "gem.text").read_bytes()[0x100:],
            "different test payloads at the two boot addresses")
    ref, rbr = rtl_events(rtl / "wave.log", EXIT[kind])
    gem, gbr, reads, returned, sent = gem_events(
        m5out / "pipeline.log.gz", EXIT[kind])
    pcs = [pc for _, pc in ref]
    if kind in PAIR_PCS:
        pcs = verify_pairs(kind, pcs, reads, rtl, m5out / "pipeline.log.gz")
    count = len(pcs) - 1
    if kind in ("fp_disabled", "fp_disabled_move", "fp_enabled_move"):
        # Both disabled cases end at the same PC. Check the actual opcode
        # so a duplicate of the arithmetic case cannot satisfy the move.
        opcode = 0x00000053 if kind == "fp_disabled" else 0xE0000553
        require((rtl / "gem.text").read_bytes()[0x104:0x108] ==
                opcode.to_bytes(4, "little"), "wrong FP instruction")
    if kind in ("redirect_trap", "illegal_trap", "fp_disabled", "fp_disabled_move"):
        # smart_run exposes the faulting instruction on the retire port.
        # Minor counts it but emits no successful Exec line for it.
        require(pcs[:3] == [0x100, 0x104, 0x180], "wrong exception PC")
        del pcs[1]
        rtl_reads = [addr for _, addr in rtl_loads(rtl)]
        require([addr for _, addr in reads] == rtl_reads == [0x40000],
                "a load crossed the exception")
    elif kind == "fp_enabled_move":
        require(pcs[:3] == [0x100, 0x104, 0x108], "missing enabled FP move")
        require([addr for _, addr in reads] ==
                [addr for _, addr in rtl_loads(rtl)] == [0x40000, 0x40040],
                "enabled FP move lost a read")
    require([pc for _, pc in gem] == pcs,
            "retired PC sequence differs from OpenC906")
    require(count == state["fim_exit_icount"] - state["fim_init_icount"],
            "instruction count does not match the trace")
    if kind == "scalar":
        a, b = gaps(ref, rbr), gaps(gem, gbr)
        for pc, target in [(0x130, 0x138), (0x148, 0x150), (0x156, 0x15E),
                           (0x168, 0x100)]:
            x, y = a[pc, target, True], b[pc, target, True]
            require(x and y and set(x) == set(y), f"redirect at {pc:#x}")
        for pc in (0x104, 0x108, 0x110, 0x114, 0x118, 0x120, 0x124,
                   0x140, 0x144):
            x, y = a[pc, pc+4, False], b[pc, pc+4, False]
            require(len(x) == 31 and x == y, f"forwarding at {pc:#x}")
    elif kind in ("dependencies", "reservations", "writers"):
        # Ignore the first iteration, where backing memories differ.
        # Every warm occurrence matters, including deferred loads.
        if kind == "dependencies":
            intervals = {0x104: 1, 0x108: 2}
            repeat = 11
        elif kind == "reservations":
            intervals = {0x100: 2, 0x104: 2}
            repeat = 15
        else:
            intervals = {0x100: 2, 0x10C: 2, 0x118: 2, 0x11C: 2,
                         0x124: 0, 0x128: 1, 0x12C: 2, 0x134: 3,
                         0x140: 3, 0x14C: 3, 0x150: 1, 0x158: 0,
                         0x15C: 2, 0x160: 2, 0x168: 0, 0x16C: 1,
                         0x170: 1, 0x178: 0, 0x17C: 0}
            repeat = 15
        for pc, expected in intervals.items():
            for name, trace in (("RTL", ref), ("gem5", gem)):
                observed = [b-a-1 for (a, src), (b, dst) in zip(trace, trace[1:])
                            if src == pc and dst == pc + 4]
                require(len(observed) == repeat + 1 and
                        observed[1:] == [expected] * repeat,
                        f"{name} dependency at {pc:#x}, gaps {observed}")
    elif kind == "fills":
        offsets = (0, 128, 64, 320, 192, 448, 456, 704)
        expected = [0x40000 + row*1536 + offset
                    for _ in range(2) for row in range(12) for offset in offsets]
        require([addr for _, addr in reads] == expected,
                "unexpected demand, including a possible wrong-path load")
        initial = [tick for tick, _ in reads if tick < returned]
        start = reads[0][0]
        require(initial == [start + i*PERIOD for i in (0, 1, 2, 4, 5)],
                "independent loads failed to overlap")
        require(sent == start + 5*PERIOD, "unexpected first refill request")
    elif kind == "pages":
        across = [0x41000 + i * (4096 + 64) for i in range(5)]
        same = [0x45A00 + i * 64 for i in range(5)]
        require([addr for _, addr in reads] == (across + same) * 4,
                "unexpected page stream")
        # Compare requests into D-cache. Minor retires the cold accesses
        # only after the actual replies, unlike the C906 load pipeline.
        for n in range(4):
            group = [t for t, _ in reads[10*n:10*n+5]]
            expect = 10 if n == 0 else 1
            require(all(b-a == expect*PERIOD for a, b in zip(group, group[1:])),
                    "wrong machine-mode data translation timing")
            if n == 0:
                require(group[-1] < returned, "cold fills failed to overlap")
    elif kind == "fence":
        for pc in (0x10C, 0x120):
            require(sum(1 for _, addr in gem if addr == pc) == 12,
                    "missing barrier")
    elif kind == "overlap_fence":
        released, issued = [], []
        with gzip.open(m5out / "pipeline.log.gz", "rt") as stream:
            for line in stream:
                if "Moving last barrier out of store buffer" in line:
                    released.append(int(line.split(":")[0]))
                if "Issuing memory barrier inst:" in line:
                    issued.append(int(line.split(":")[0]))
        require(len(issued) == len(released) == 2,
                "a younger fence replaced the outstanding barrier")
        require([addr for _, addr in reads] == [0x40040, 0x40000],
                "unexpected demand across two fences")
        require(issued[0] < released[0] <= issued[1] < released[1] and
                all(tick >= end for (tick, _), end in zip(reads, released)),
                "a memory access crossed an unresolved fence")
    elif kind == "pending":
        # A late sample or a fence could make the right value appear
        # without actually observing the buffered store at fim_exit.
        end = state["metadata"]["tick"]
        require(gem[-2:] == [(end // PERIOD - 1, 0x120),
                             (end // PERIOD, 0x124)],
                "store and exit must retire on adjacent edges")
        with gzip.open(m5out / "pipeline.log.gz", "rt") as stream:
            require(any(line.lstrip().startswith(f"{end}:") and
                        "to StoreBufferNeedsRetry" in line and
                        "pc: 0x40000120 (sd)" in line for line in stream),
                    "the last store must still be waiting at exit")
    print(f"{kind} passed with {len(gem)} matching instruction PCs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=EXIT)
    parser.add_argument("m5out", type=Path)
    parser.add_argument("rtl", type=Path)
    args = parser.parse_args()
    verify(args.kind, args.m5out, args.rtl)
