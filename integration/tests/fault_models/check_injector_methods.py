# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Compile the injector's and the cache ECC model's own methods against a
recording memory and cache, and run them. Needs a C++ compiler, no gem5
build. An optional argument names another checkout to test."""

from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]

CACHE_METHODS = (
    "registerFimEccFault", "applyFimEccDecode", "fimShipArrayByte",
    "handleFimEccWriteScrub", "fimUnseenWrongBits", "fimShowUnseenError",
    "handleFimEccEviction", "fimDrainEccFaults",
    "writebackBlk", "writecleanBlk", "writebackVisitor",
)


def method(source, name):
    lines = source.splitlines(keepends=True)
    start, = (i for i, line in enumerate(lines)
              if line.startswith(name + "("))
    end = next(i for i in range(start, len(lines)) if lines[i] == "}\n")
    return "".join(lines[start - 1:end + 1])


def main():
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT
    gem5_src = root / "gem5" / "src"
    controller = (root / "integration/simobjects-fim/fim/fim_controller.cc"
                  ).read_text()
    cache = (gem5_src / "mem/cache/base.cc").read_text()
    snoop = (gem5_src / "mem/cache/cache.cc").read_text()
    header = (gem5_src / "mem/cache/base.hh").read_text()
    record = header[header.index("    struct FimEccFaultRecord"):]
    record = record[:record.index("    };\n") + len("    };\n")]
    with tempfile.TemporaryDirectory() as work:
        scratch = Path(work)
        # A header the gem5 build generates.
        (scratch / "config").mkdir()
        (scratch / "config/have_deprecated_namespace.hh").write_text(
            "#define HAVE_DEPRECATED_NAMESPACE 0\n")
        (scratch / "ecc_record.inc").write_text(record)
        (scratch / "cache_methods.inc").write_text(
            "\n".join(method(cache, "BaseCache::" + name)
                      for name in CACHE_METHODS)
            + method(snoop, "Cache::handleSnoop"))
        (scratch / "controller_methods.inc").write_text(
            "\n".join(method(controller, "FIMController::" + name)
                      for name in ("applyFaultModelByte", "injectCacheFault",
                                   "injectDramFault")))
        exe = scratch / "injector-test"
        subprocess.run(["c++", "-std=c++17", "-O1", "-Wall", "-Werror",
                        "-DTRACING_ON=0", "-I", str(gem5_src),
                        "-I", str(scratch),
                        str(HERE / "injector_methods_test.cc"),
                        str(gem5_src / "base/cprintf.cc"),
                        "-o", str(exe)], timeout=60, check=True)
        subprocess.run([exe], timeout=30, check=True)


if __name__ == "__main__":
    main()
