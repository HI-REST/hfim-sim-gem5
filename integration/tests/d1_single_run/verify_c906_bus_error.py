# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Check timing/bus_error.S on OpenC906 and on the D1 model.

The program compares its own trap log with the table in its data. This
check adds that the table is the log OpenC906 wrote, case by case, that
the log the model wrote is the same one, and that both machines passed.
"""

import argparse
import configparser
import json
from pathlib import Path

from verify_c906_timing import check

TAG = 0xA5 << 56
ADDRESS = 0x1000000
ONES = 2**64 - 1
# Offset of `expect` in the data section, after `data` and `result`.
EXPECT = 64
# mcause, mepc from fim_init, mtval, s1, s3, s8, s5.
TRAP = 7
# The two buses take a different time to answer. The read nobody waits
# for must still trap after a number of instructions of the same order.
WINDOW_FACTOR = 4


def require(condition, message):
    if not condition:
        raise ValueError(message)


def trap_log(wave):
    """The values the program wrote to mscratch behind their tags."""
    values = []
    with wave.open() as stream:
        for line in stream:
            if line.startswith("LOG ") and "x" not in line.split()[1]:
                values.append(int(line.split()[1], 16))
    require(values and len(values) % 2 == 0, "incomplete OpenC906 log")
    require(values[::2] == [TAG + i for i in range(len(values) // 2)],
            "a log entry of OpenC906 was lost or repeated")
    return values[1::2]


def model_log(state):
    """The log the program wrote to `table` on the model, up to its end."""
    require("table" in state["variables"],
            "the golden did not observe `table`")
    data = bytes(state["variables"]["table"]["data"])
    values = [int.from_bytes(data[i:i + 8], "little")
              for i in range(0, len(data) - len(data) % 8, 8)]
    while values and values[-1] == 0:
        values.pop()
    return values


def verify(m5out, rtl):
    check(m5out / "config.ini")
    ini = configparser.ConfigParser(interpolation=None)
    ini.optionxform = str
    ini.read(m5out / "config.ini")
    require(ini.get("system.cpu", "executeC906BusError", fallback=None) ==
            "true", "the model does not react to a data bus error")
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
    require((rtl / "rtl.data").read_bytes() ==
            (rtl / "gem.data").read_bytes(),
            "different tables at the two boot addresses")

    log = trap_log(rtl / "wave.log")
    table, window = log[:-TRAP], log[-TRAP:]
    data = (rtl / "rtl.data").read_bytes()[EXPECT:]
    expect = b"".join(value.to_bytes(8, "little") for value in table)
    require(data[:len(expect)] == expect and
            not any(data[len(expect):len(expect) + 64 - len(expect) % 64]),
            "the table of the program is not the log of OpenC906")
    # How far the core runs before the last trap depends on the bus.
    require(window[0] == 5 and window[2] == ADDRESS and
            window[3] == ONES and window[6] > 0,
            "the read nobody waits for did not trap as a late bus error")
    model = model_log(state)
    require(model[:-TRAP] == table,
            "the log of the model is not the log of OpenC906")
    last = model[-TRAP:]
    # The loop has two instructions; the trap follows either of them.
    require(last[0] == window[0] and abs(last[1] - window[1]) <= 4 and
            last[2:6] == window[2:6],
            "the read nobody waits for trapped differently on the model")
    turns = last[6]
    require(window[6] <= turns * WINDOW_FACTOR and
            turns <= window[6] * WINDOW_FACTOR,
            "the read nobody waits for trapped after a different order "
            "of instructions on the model")
    traps = sum(1 for value in table if value in (5, 7))
    print(f"bus_error passed with {len(table)} logged values, "
          f"{window[6]} loop turns before the last trap on OpenC906 "
          f"and {turns} on the model")
    return traps


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("m5out", type=Path)
    parser.add_argument("rtl", type=Path)
    args = parser.parse_args()
    verify(args.m5out, args.rtl)
