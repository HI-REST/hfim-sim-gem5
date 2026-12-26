# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Check the fault models live, in the built image (integration/BUILD.md has
the docker command):

    python3 integration/tests/fault_models/check_live.py

Prints PASS or FAIL per check and ends with status 1 if one failed. Runs
gem5 as many times at once as --jobs says (default: the CPUs, at most 8);
each run takes seconds. Needs gem5.opt and riscv64-linux-gnu-gcc."""

import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CONFIGS = ROOT / "integration" / "configs"

VICTIM_WORD = 256                       # live_probe.c
POOL_WORDS = 5 * 1024 * 1024 // 8
PROGRAMS = {
    "dirty": [],
    "clean": ["-DCLEAN"],
    "read": ["-DREAD_FIRST"],
    "near": ["-DSTORE_NEAR"],
    "stay": ["-DRESIDENT"],
    "stay_clean": ["-DCLEAN", "-DRESIDENT"],
    "pool": [f"-DPOOL={POOL_WORDS}"],
}
CACHE = ["--cpu-type=TimingSimpleCPU", "--l1d-size=4kB", "--l1d-assoc=1"]
MEMORY = ["--cpu-type=AtomicSimpleCPU", "--mem-size=8MB"]
SEEDS = range(1, 9)
ULTRA_OFFSETS = (1000, 2000, 3000, 4000)


class Run:
    def __init__(self, log, code, folder):
        self.log, self.code = log, code
        self.sum = next(iter(re.findall(r"^sum (\d+)$", log, re.M)), None)
        self.sum = None if self.sum is None else int(self.sum)
        self.report = self.load(folder / "report.json")
        self.state = self.load(folder / "state.json")

    @staticmethod
    def load(path):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return {}

    def lines(self, text):
        return [line for line in self.log.splitlines() if text in line]

    def target(self):
        return self.report.get("target", "")


class Bench:
    def __init__(self, gem5, work, limit):
        self.gem5, self.work, self.limit = gem5, work, limit
        self.symbols = {}
        for name, flags in PROGRAMS.items():
            elf = work / f"{name}.elf"
            subprocess.run(["riscv64-linux-gnu-gcc", "-O2", "-static",
                            "-fno-tree-vectorize", *flags,
                            str(HERE / "live_probe.c"), "-o", str(elf)],
                           check=True)
            table = subprocess.run(["riscv64-linux-gnu-nm", str(elf)],
                                   check=True, text=True,
                                   stdout=subprocess.PIPE).stdout
            self.symbols[name] = {
                part[2]: int(part[0], 16)
                for part in map(str.split, table.splitlines())
                if len(part) == 3}

    def run(self, label, program, script, *options):
        folder = self.work / label
        folder.mkdir()
        symbols = self.symbols[program]
        command = [self.gem5, "-d", str(folder), str(CONFIGS / script),
                   f"--cmd={self.work / program}.elf",
                   f"--state-dump={folder / 'state.json'}",
                   f"--fim-init-addr={symbols['fim_init']:#x}",
                   f"--fim-exit-addr={symbols['fim_exit']:#x}", *options]
        if script == "fim_inject.py":
            command.append(f"--injection-report={folder / 'report.json'}")
        with open(folder / "log", "w") as log:
            try:
                code = subprocess.run(command, stdout=log,
                                      stderr=subprocess.STDOUT,
                                      timeout=self.limit).returncode
            except subprocess.TimeoutExpired:
                code = "timeout"
        return Run((folder / "log").read_text(errors="replace"), code, folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gem5", default=str(
        ROOT / "gem5/build/RISCV/gem5.opt"))
    parser.add_argument("--jobs", type=int,
                        default=min(8, os.cpu_count() or 1))
    parser.add_argument("--timeout", type=int, default=120,
                        help="seconds for one gem5 run")
    parser.add_argument("--keep", metavar="DIR",
                        help="keep the runs in this new directory")
    args = parser.parse_args()
    if args.keep:
        Path(args.keep).mkdir(parents=True)
        return check(args, Path(args.keep).resolve())
    with tempfile.TemporaryDirectory() as work:
        return check(args, Path(work))


def check(args, work):
    bench = Bench(args.gem5, work, args.timeout)
    failed = []

    def verdict(item, text, good, run):
        print(f"{'PASS' if good else 'FAIL'} {item} {text}", flush=True)
        if not good:
            failed.append(item)
            print(f"     exit {run.code}, sum {run.sum}, "
                  f"report {run.target() or 'none'} "
                  f"{run.report.get('original_value')} -> "
                  f"{run.report.get('faulty_value')}")
            for line in run.lines("FIM-")[:6] or run.log.splitlines()[-4:]:
                print("     " + line)

    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        golden = dict(zip(PROGRAMS, pool.map(
            lambda name: bench.run("golden_" + name, name, "fim_golden.py",
                                   *(MEMORY if name == "pool" else CACHE)),
            PROGRAMS)))
        for name, run in golden.items():
            good = (run.code == 0 and run.sum is not None and
                    0 < run.state.get("fim_init_icount", 0) < 2 ** 63)
            verdict("golden", f"{name}: runs and writes state_dump.json",
                    good, run)
        if failed:
            return 1

        def start(label, program, offset, *options):
            at = golden[program].state["fim_init_icount"] + offset
            return pool.submit(bench.run, label, program, "fim_inject.py",
                               f"--inject-at-instr={at}", *options)

        def cache(label, program, *options):
            line = (bench.symbols[program]["arr"] // 64 +
                    VICTIM_WORD // 8) % 64
            return start(label, program, 1000, *CACHE, "--fault-type=cache",
                         "--fault-target=l1d", f"--cache-set={line}",
                         "--cache-way=0", "--cache-byte=0", *options)

        ecc = ["--cache-ecc", "--cache-ecc-policy-l1d=secded"]
        parity = ["--cache-ecc", "--cache-ecc-policy-l1d=parity"]
        runs = {
            "off": cache("off", "dirty", "--fault-mask=1"),
            "secded_1": cache("secded_1", "dirty", "--fault-mask=1", *ecc),
            "secded_2": cache("secded_2", "dirty", "--fault-mask=6", *ecc),
            "parity_1": cache("parity_1", "dirty", "--fault-mask=1", *parity),
            "check_1": cache("check_1", "dirty", "--fault-mask=1", *ecc,
                             "--check-bit-fault"),
            "read_1": cache("read_1", "read", "--fault-mask=1", *ecc),
            "read_2": cache("read_2", "read", "--fault-mask=6", *ecc),
            "clean_1": cache("clean_1", "clean", "--fault-mask=1", *ecc),
            "near_2": cache("near_2", "near", "--fault-mask=6", *ecc),
            "none_1": cache("none_1", "near", "--fault-mask=1", "--cache-ecc",
                            "--cache-ecc-policy-l1d=none"),
        }
        # What the state dump shows of a line that is still in the L1D.
        for name, program, mask, options in (
                ("secded_1", "stay", 1, ecc), ("secded_3", "stay", 7, ecc),
                ("parity_2", "stay", 6, parity), ("off", "stay", 1, []),
                ("clean_off", "stay_clean", 1, []),
                ("clean_3", "stay_clean", 7, ecc)):
            arr = bench.symbols[program]["arr"]
            runs["dump_" + name] = cache(
                "dump_" + name, program, f"--fault-mask={mask}", *options,
                f"--observable-vars=arr:{arr:#x}:4096")
        # The byte is 0x01: bit 0 is 1, bit 1 is 0.
        for name, options in (("off", []), ("ecc", ecc)):
            runs["stuck1_" + name] = cache(
                "stuck1_" + name, "dirty", "--fault-model=stuck_at_1",
                "--fault-mask=1", *options)
            runs["stuck0_" + name] = cache(
                "stuck0_" + name, "dirty", "--fault-model=stuck_at_0",
                "--fault-mask=2", *options)
            runs["stuck0_hit_" + name] = cache(
                "stuck0_hit_" + name, "dirty", "--fault-model=stuck_at_0",
                "--fault-mask=1", *options)

        def dram(label, seed, *options):
            return start(label, "pool", 1000, *MEMORY, "--fault-type=dram",
                         "--fault-target=dram", f"--dram-seed={seed}",
                         *options)

        one = ["--dram-error-model=single_bit"]
        seeds = {seed: dram(f"dram_{seed}", seed, *one) for seed in SEEDS}
        for offset in ULTRA_OFFSETS:
            runs[f"tag_{offset}"] = start(
                f"tag_{offset}", "dirty", offset, *CACHE,
                "--fault-type=cache_tag_parity",
                "--fault-target=cache_tag_parity", "--fault-mask=1")
        runs["tag_again"] = start(
            "tag_again", "dirty", ULTRA_OFFSETS[0], *CACHE,
            "--fault-type=cache_tag_parity",
            "--fault-target=cache_tag_parity", "--fault-mask=1")

        # A seed whose address lies in the program's data: without ECC the
        # sum shows the flip.
        right = golden["pool"].sum
        flips = {seed: future.result() for seed, future in seeds.items()}
        hits = [seed for seed, run in flips.items()
                if run.sum not in (None, right)]
        if hits:
            seed = hits[0]
            many = ["--dram-error-model=multi_bit"]
            for name, options in (
                    ("d1", [*one, "--dram-ecc"]),
                    ("d2_off", [*many, "--dram-mbu-count=2"]),
                    ("d2", [*many, "--dram-mbu-count=2", "--dram-ecc"]),
                    ("d3_off", [*many, "--dram-mbu-count=3"]),
                    ("d3", [*many, "--dram-mbu-count=3", "--dram-ecc"])):
                runs[name] = dram(name, seed, *options)
        runs = {name: future.result() for name, future in runs.items()}

    # 1. Dirty writeback under ECC
    good = golden["dirty"].sum

    def left(name, sums, marker, text, base=good):
        run = runs[name]
        verdict("writeback", text, run.code == 0 and run.sum == base + sums and
                (marker is None or bool(run.lines(marker))) and
                run.report.get("original_value", "x")[-2:] == "01", run)

    left("off", -1, "in-place flip", "without ECC: the wrong byte comes back")
    left("secded_1", -1, "latent_dirty", "SECDED, 1 bit, never read")
    left("secded_2", 6, "latent_dirty", "SECDED, 2 bits, never read")
    left("parity_1", -1, "latent_dirty", "parity, 1 bit, never read")
    left("read_1", -1, "FIM-ECC corrected bits=1",
         "SECDED, 1 bit, corrected on a read before", golden["read"].sum)
    left("check_1", 0, "latent_dirty", "check bit: the data stays right")
    left("clean_1", 0, "latent_clean", "clean line: the fault is dropped",
         golden["clean"].sum)
    left("near_2", 6, "latent_dirty", "SECDED, 2 bits: a store to another "
         "word of the line leaves the fault", golden["near"].sum)
    left("none_1", -1, "in-place flip", "policy none beside an ECC: the "
         "wrong byte comes back", golden["near"].sum)
    for name, shown in (("secded_1", 1), ("secded_3", 6), ("parity_2", 7),
                        ("off", 0), ("clean_off", 0), ("clean_3", 6)):
        run = runs["dump_" + name]
        data = run.state.get("variables", {}).get("arr", {}).get("data", [])
        right_line = [b for i in range(VICTIM_WORD, VICTIM_WORD + 8)
                      for b in (3 * i + 1).to_bytes(8, "little")]
        at = VICTIM_WORD * 8
        verdict("dump", f"{name}: byte {shown}, the rest right",
                run.code == 0 and
                data[at:at + 64] == [shown] + right_line[1:], run)
    # The run ends on an abort after this line, so only the line counts.
    verdict("writeback", "SECDED, 2 bits, read: FIM-ECC detected is logged",
            bool(runs["read_2"].lines("FIM-ECC detected bits=2")),
            runs["read_2"])

    # 2. DRAM ECC
    if not hits:
        verdict("dram-ecc", f"no seed of {list(SEEDS)} hits the program's "
                "data", False, flips[SEEDS[0]])
    else:
        address = re.search(r"0x[0-9a-f]+", flips[hits[0]].target()).group()
        word = int(address, 16) & ~7

        def says(run, text):
            found = [line.split("info: ", 1)[-1]
                     for line in run.lines("FIM-DRAM-ECC")]
            return found == [f"FIM-DRAM-ECC {text} addr={word:#x}"]

        run = runs["d1"]
        verdict("dram-ecc", "1 bit: corrected, the sum is right",
                run.sum == right and says(run, "corrected bits=1") and
                run.target() == f"dram_ecc_corrected[{address}]", run)
        for bits, name in ((2, "detected"), (3, "silent")):
            run, off = runs[f"d{bits}"], runs[f"d{bits}_off"]
            verdict("dram-ecc", f"{bits} bits: {name}, the sum is as wrong "
                    "as without ECC", run.sum == off.sum != right and
                    says(run, f"{name} bits={bits}") and
                    run.target() == off.target() != "", run)
            verdict("dram-ecc", f"{bits} bits, ECC off: no ECC line",
                    not off.lines("FIM-DRAM-ECC"), off)

    # 3. Stuck-at
    for name in ("off", "ecc"):
        for value in (1, 0):
            run = runs[f"stuck{value}_{name}"]
            verdict("stuck-at", f"ECC {name}, stuck_at_{value} without "
                    "effect: reported, the sum is right",
                    run.code == 0 and run.sum == good and
                    run.report.get("original_value", "x")[-2:] == "01" and
                    run.report.get("faulty_value") ==
                    run.report.get("original_value") and
                    not run.lines("FIM-ECC registered") and
                    not run.lines("in-place flip"), run)
        run = runs[f"stuck0_hit_{name}"]
        verdict("stuck-at", f"ECC {name}, stuck_at_0 with effect: the wrong "
                "byte comes back", run.code == 0 and run.sum == good - 1, run)

    # 4. Seed of the micro-architectural draws
    tags = [runs[f"tag_{offset}"] for offset in ULTRA_OFFSETS]
    targets = [run.target() for run in tags]
    verdict("seed", "cache_tag_parity: other instants, other lines "
            f"({', '.join(targets)})",
            all(targets) and len(set(targets)) > 1, tags[0])
    verdict("seed", "cache_tag_parity: the same instant, the same line",
            runs["tag_again"].target() == targets[0] != "",
            runs["tag_again"])

    print("all checks passed" if not failed else f"{len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
