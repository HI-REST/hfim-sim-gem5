# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Link the same directed program for OpenC906 smart_run and the D1 model."""

import argparse
import hashlib
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
LIMIT = 256 * 1024


def build(case, directory, prefix):
    directory.mkdir()
    for machine, base in (("rtl", 0), ("gem", 0x40000000)):
        program = machine + ".elf"
        subprocess.run(
            [prefix + "gcc", "-nostdlib", "-static", "-nostartfiles",
             "-march=rv64imac_zicsr", "-mabi=lp64", "-Wl,--no-relax",
             f"-Wl,--defsym,BASE={base}", f"-Wl,-T,{HERE / 'probe.ld'}",
             "-D" + machine.upper(), HERE / (case + ".S"), "-o", program],
            cwd=directory, check=True)
        for section in ("text", "data"):
            subprocess.run(
                [prefix + "objcopy", "-j", "." + section, "-O", "binary",
                 program, machine + "." + section], cwd=directory, check=True)

    rtl = (directory / "rtl.text").read_bytes()[0x100:]
    gem = (directory / "gem.text").read_bytes()[0x100:]
    if not rtl or rtl != gem:
        raise ValueError("the two test payloads must be identical")
    for section, file in (("text", "inst.pat"), ("data", "data.pat")):
        data = (directory / ("rtl." + section)).read_bytes()
        if not 0 < len(data) <= LIMIT:
            raise ValueError("section does not fit the testbench")
        # smart_run loads a word on each line in increasing byte order.
        padded = data.ljust(LIMIT, b"\0")
        with (directory / file).open("x") as stream:
            for i in range(0, LIMIT, 4):
                print(padded[i:i+4].hex(), file=stream)
    print(case, len(rtl), "common text bytes", hashlib.sha256(rtl).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=sorted(p.stem for p in HERE.glob("*.S")))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--prefix", default="riscv64-unknown-elf-")
    args = parser.parse_args()
    build(args.case, args.directory, args.prefix)
